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

int main(int argc, char **argv) {
    if (argc < 4) { fprintf(stderr, "usage: %s dev secs outfile\n", argv[0]); return 2; }
    const char *dev = argv[1]; double secs = atof(argv[2]); const char *out = argv[3];
    int rc = 1, fd = -1, if0 = 0, if2 = 2, claimed0 = 0, claimed2 = 0;
    int alt0_set = 0, alt2_set = 0, in_flight = 0;
    FILE *f = NULL;
    enum { N = 16, NPKT = 8 };
    struct urb_ctx *ur[3][N];
    memset(ur, 0, sizeof(ur));
    const int eps[3] = {0x82, 0x81, 0x83};
    const int maxps[3] = {512, 8, 64};
    if (strcmp(out, "-") == 0) { f = stdout; setvbuf(f, NULL, _IONBF, 0); }
    else { f = fopen(out, "wb"); if (!f) { perror("fopen"); return 1; } }
    signal(SIGINT, on_sig); signal(SIGTERM, on_sig); signal(SIGPIPE, SIG_IGN);
    fd = open(dev, O_RDWR);
    if (fd < 0) { fprintf(stderr, "open %s: %s (run scripts/prep_usb.sh?)\n", dev, strerror(errno)); goto cleanup; }
    if (ioctl(fd, USBDEVFS_CLAIMINTERFACE, &if0) < 0) { fprintf(stderr, "claim interface 0: %s\n", strerror(errno)); goto cleanup; }
    claimed0 = 1;
    if (ioctl(fd, USBDEVFS_CLAIMINTERFACE, &if2) < 0) { fprintf(stderr, "claim interface 2: %s (is snd-usb-audio still attached? run scripts/prep_usb.sh)\n", strerror(errno)); goto cleanup; }
    claimed2 = 1;
    struct usbdevfs_setinterface si = {.interface = 0, .altsetting = 3};
    if (ioctl(fd, USBDEVFS_SETINTERFACE, &si) < 0) { fprintf(stderr, "set interface 0 alt 3: %s\n", strerror(errno)); goto cleanup; }
    alt0_set = 1;
    struct usbdevfs_setinterface si2 = {.interface = 2, .altsetting = 1};
    if (ioctl(fd, USBDEVFS_SETINTERFACE, &si2) < 0) { fprintf(stderr, "set interface 2 alt 1: %s\n", strerror(errno)); goto cleanup; }
    alt2_set = 1;
    for (int e = 0; e < 3; e++) {
        for (int i = 0; i < N; i++) {
            ur[e][i] = make_urb(eps[e], maxps[e], NPKT);
            if (!ur[e][i]) { fprintf(stderr, "out of memory\n"); goto cleanup; }
            if (ioctl(fd, USBDEVFS_SUBMITURB, ur[e][i]->urb) < 0) {
                fprintf(stderr, "submit endpoint 0x%x: %s\n", eps[e], strerror(errno)); goto cleanup;
            }
            in_flight++;
        }
    }
    long long t0 = now_ns();
    while (!stop_flag) {
        if (secs > 0 && (now_ns() - t0) / 1e9 > secs) break;
        void *done = NULL;
        if (ioctl(fd, USBDEVFS_REAPURBNDELAY, &done) < 0) {
            if (errno == EAGAIN) { usleep(50); continue; }
            fprintf(stderr, "reap URB: %s\n", strerror(errno)); break;
        }
        in_flight--;
        struct usbdevfs_urb *urb = done; struct urb_ctx *c = NULL;
        for (int e = 0; e < 3; e++) for (int i = 0; i < N; i++)
            if (ur[e][i] && ur[e][i]->urb == urb) c = ur[e][i];
        if (!c) continue;
        int off = 0;
        for (int i = 0; i < c->urb->number_of_packets; i++) {
            const struct usbdevfs_iso_packet_desc *pkt = &c->urb->iso_frame_desc[i];
            unsigned int al = pkt->status ? 0 : pkt->actual_length;
            // In recordings, retain a zero-length record for a lost 1 ms audio slot.
            if ((al > 0 || (f != stdout && c->ep == 0x83)) &&
                write_record(f, now_ns(), c->ep, al, c->buf + off) < 0) {
                fprintf(stderr, "output write failed: %s\n", strerror(errno)); stop_flag = 1; break;
            }
            off += c->maxpacket;
        }
        if (stop_flag) break;
        if (ioctl(fd, USBDEVFS_SUBMITURB, urb) < 0) {
            fprintf(stderr, "resubmit endpoint 0x%x: %s\n", c->ep, strerror(errno)); break;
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
        if (alt0_set) ioctl(fd, USBDEVFS_RELEASEINTERFACE, &if0);
        if (alt2_set) ioctl(fd, USBDEVFS_RELEASEINTERFACE, &if2);
        if (claimed2 && !alt2_set) ioctl(fd, USBDEVFS_RELEASEINTERFACE, &if2);
        if (claimed0 && !alt0_set) ioctl(fd, USBDEVFS_RELEASEINTERFACE, &if0);
        close(fd);
    }
    if (f) { if (fflush(f) != 0 && rc == 0) rc = 1; if (f != stdout) fclose(f); }
    for (int e = 0; e < 3; e++) for (int i = 0; i < N; i++) {
        if (ur[e][i]) { free(ur[e][i]->urb); free(ur[e][i]->buf); free(ur[e][i]); }
    }
    return rc;
}
