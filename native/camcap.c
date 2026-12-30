#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <time.h>
#include <signal.h>
#include <sys/ioctl.h>
#include <linux/usbdevice_fs.h>

static volatile sig_atomic_t stop_flag = 0;
static void on_sig(int s) { (void)s; stop_flag = 1; }

struct urb_ctx { struct usbdevfs_urb *urb; unsigned char *buf; int ep, maxpacket; };

static struct urb_ctx *make_urb(int ep, int maxpacket, int npackets) {
    struct urb_ctx *c = calloc(1, sizeof(*c));
    if (!c) return NULL;
    c->ep = ep; c->maxpacket = maxpacket;
    size_t sz = sizeof(struct usbdevfs_urb) + npackets * sizeof(struct usbdevfs_iso_packet_desc);
    c->urb = calloc(1, sz); c->buf = calloc(1, npackets * maxpacket);
    if (!c->urb || !c->buf) return NULL;
    c->urb->type = USBDEVFS_URB_TYPE_ISO; c->urb->endpoint = ep; c->urb->flags = USBDEVFS_URB_ISO_ASAP;
    c->urb->buffer = c->buf; c->urb->buffer_length = npackets * maxpacket;
    c->urb->number_of_packets = npackets; c->urb->start_frame = 0;
    for (int i = 0; i < npackets; i++) c->urb->iso_frame_desc[i].length = maxpacket;
    return c;
}
static long long now_ns(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}
static int write_record(FILE *f, long long ts, unsigned char ep, unsigned int len, const unsigned char *data) {
    unsigned char l0 = len & 0xff, l1 = (len >> 8) & 0xff;
    if (fwrite(&ts, 8, 1, f) != 1 || fputc(ep, f) == EOF || fputc(l0, f) == EOF || fputc(l1, f) == EOF) return -1;
    if (len && fwrite(data, 1, len, f) != len) return -1;
    return 0;
}

enum { NO_BANDWIDTH = 3 };

static int capture(const char *dev, double secs, const char *out, int alt, int stats) {
    int rc = 1, fd = -1, if0 = 0, if2 = 2, claimed0 = 0, claimed2 = 0;
    int in_flight = 0, started = 0;
    unsigned long packet_errors = 0, urb_errors = 0;
    FILE *f = NULL;
    enum { N = 16, NPKT = 8 };
    struct urb_ctx *ur[3][N];
    memset(ur, 0, sizeof(ur));
    const int eps[3] = {0x82, 0x81, 0x83};
    const int maxps[3] = {128 * (alt + 1), 8, 64};
    if (strcmp(out, "-") == 0) { f = stdout; setvbuf(f, NULL, _IONBF, 0); }
    else { f = fopen(out, "wb"); if (!f) { perror("fopen"); return 1; } }
    fd = open(dev, O_RDWR);
    if (fd < 0) { fprintf(stderr, "open %s: %s (run scripts/prep_usb.sh?)\n", dev, strerror(errno)); goto cleanup; }
    if (ioctl(fd, USBDEVFS_CLAIMINTERFACE, &if0) < 0) { fprintf(stderr, "claim interface 0: %s\n", strerror(errno)); goto cleanup; }
    claimed0 = 1;
    if (ioctl(fd, USBDEVFS_CLAIMINTERFACE, &if2) < 0) { fprintf(stderr, "claim interface 2: %s (is snd-usb-audio still attached? run scripts/prep_usb.sh)\n", strerror(errno)); goto cleanup; }
    claimed2 = 1;
    // Sony CamBEChangeAlternateSetting programs the device in four-byte units.
    unsigned char limit = maxps[0] / 4;
    struct usbdevfs_ctrltransfer ctrl = {
        .bRequestType = 0x40, .bRequest = 0x88, .wIndex = 0x27,
        .wLength = 1, .timeout = 1000, .data = &limit
    };
    int n = ioctl(fd, USBDEVFS_CONTROL, &ctrl);
    if (n != 1) {
        fprintf(stderr, "configure camera packet limit: %s\n", n < 0 ? strerror(errno) : "short write");
        goto cleanup;
    }
    struct usbdevfs_setinterface si = {.interface = 0, .altsetting = alt};
    if (ioctl(fd, USBDEVFS_SETINTERFACE, &si) < 0) {
        if (errno == ENOSPC) rc = NO_BANDWIDTH;
        fprintf(stderr, "set interface 0 alt %d: %s\n", alt, strerror(errno)); goto cleanup;
    }
    struct usbdevfs_setinterface si2 = {.interface = 2, .altsetting = 1};
    if (ioctl(fd, USBDEVFS_SETINTERFACE, &si2) < 0) {
        if (errno == ENOSPC) rc = NO_BANDWIDTH;
        fprintf(stderr, "set interface 2 alt 1: %s\n", strerror(errno)); goto cleanup;
    }
    for (int e = 0; e < 3; e++) {
        for (int i = 0; i < N; i++) {
            ur[e][i] = make_urb(eps[e], maxps[e], NPKT);
            if (!ur[e][i]) { fprintf(stderr, "out of memory\n"); goto cleanup; }
            if (ioctl(fd, USBDEVFS_SUBMITURB, ur[e][i]->urb) < 0) {
                if (errno == ENOSPC) rc = NO_BANDWIDTH;
                fprintf(stderr, "submit endpoint 0x%x: %s\n", eps[e], strerror(errno)); goto cleanup;
            }
            in_flight++;
        }
    }
    started = 1;
    if (stats) fprintf(stderr, "USB alt %d: %d bytes/packet, register 0x27=0x%02x\n", alt, maxps[0], limit);
    long long t0 = now_ns();
    while (!stop_flag) {
        if (secs > 0 && (now_ns() - t0) / 1e9 > secs) break;
        void *done = NULL;
        if (ioctl(fd, USBDEVFS_REAPURBNDELAY, &done) < 0) {
            if (errno == EAGAIN) { usleep(50); continue; }
            if (errno == EINTR) continue;
            fprintf(stderr, "reap URB: %s\n", strerror(errno)); goto cleanup;
        }
        in_flight--;
        struct usbdevfs_urb *urb = done; struct urb_ctx *c = NULL;
        for (int e = 0; e < 3; e++) for (int i = 0; i < N; i++)
            if (ur[e][i] && ur[e][i]->urb == urb) c = ur[e][i];
        if (!c) continue;
        if (urb->status) urb_errors++;
        int off = 0;
        for (int i = 0; i < c->urb->number_of_packets; i++) {
            const struct usbdevfs_iso_packet_desc *pkt = &c->urb->iso_frame_desc[i];
            if (pkt->status) packet_errors++;
            unsigned int al = pkt->status ? 0 : pkt->actual_length;
            // Retain zero-length records for lost 1 ms audio slots.
            if ((al > 0 || c->ep == 0x83) &&
                write_record(f, now_ns(), c->ep, al, c->buf + off) < 0) {
                fprintf(stderr, "output write failed: %s\n", strerror(errno)); goto cleanup;
            }
            off += c->maxpacket;
        }
        if (stop_flag) break;
        if (ioctl(fd, USBDEVFS_SUBMITURB, urb) < 0) {
            fprintf(stderr, "resubmit endpoint 0x%x: %s\n", c->ep, strerror(errno)); goto cleanup;
        }
        in_flight++;
    }
    rc = 0;
cleanup:
    // Drain every still-submitted URB instead of discarding it, so xHCI endpoint state stays clean.
    if (fd >= 0 && in_flight > 0) {
        long long deadline = now_ns() + 2000000000LL;
        while (in_flight > 0 && now_ns() < deadline) {
            void *done = NULL;
            if (ioctl(fd, USBDEVFS_REAPURBNDELAY, &done) < 0) { usleep(100); continue; }
            in_flight--;
        }
    }
    if (fd >= 0) {
        if (in_flight) { fprintf(stderr, "USB drain timed out\n"); rc = 1; }
        if (claimed2) ioctl(fd, USBDEVFS_RELEASEINTERFACE, &if2);
        if (claimed0) ioctl(fd, USBDEVFS_RELEASEINTERFACE, &if0);
        close(fd);
    }
    if (stats && started) fprintf(stderr, "USB errors: %lu URBs, %lu packets\n", urb_errors, packet_errors);
    if (f) { if (fflush(f) != 0 && rc == 0) rc = 1; if (f != stdout) fclose(f); }
    for (int e = 0; e < 3; e++) for (int i = 0; i < N; i++) {
        if (ur[e][i]) { free(ur[e][i]->urb); free(ur[e][i]->buf); free(ur[e][i]); }
    }
    return rc;
}

int main(int argc, char **argv) {
    if (argc < 4 || argc > 6) {
        fprintf(stderr, "usage: %s dev secs outfile [auto|3|4|5|6] [--stats]\n", argv[0]); return 2;
    }
    int automatic = argc < 5 || strcmp(argv[4], "auto") == 0;
    if (!automatic && (strlen(argv[4]) != 1 || argv[4][0] < '3' || argv[4][0] > '6')) return 2;
    int alt = automatic ? 6 : argv[4][0] - '0';
    signal(SIGINT, on_sig); signal(SIGTERM, on_sig); signal(SIGPIPE, SIG_IGN);
    for (;;) {
        int rc = capture(argv[1], atof(argv[2]), argv[3], alt, argc == 6 && !strcmp(argv[5], "--stats"));
        if (rc != NO_BANDWIDTH || !automatic || alt == 3 || stop_flag) return rc;
        --alt;
        fprintf(stderr, "USB bandwidth unavailable; retrying with alt %d\n", alt);
    }
}
