#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <sys/ioctl.h>
#include <linux/usbdevice_fs.h>

int main(int argc, char **argv) {
    if (argc < 7) {
        fprintf(stderr, "usage: %s dev bmRequestType bRequest wValue wIndex wLength [outhex]\n", argv[0]);
        return 2;
    }
    int fd = open(argv[1], O_RDWR);
    if (fd < 0) { perror("open"); return 1; }
    struct usbdevfs_ctrltransfer ct;
    memset(&ct, 0, sizeof(ct));
    ct.bRequestType = strtol(argv[2], NULL, 0);
    ct.bRequest = strtol(argv[3], NULL, 0);
    ct.wValue = strtol(argv[4], NULL, 0);
    ct.wIndex = strtol(argv[5], NULL, 0);
    ct.wLength = strtol(argv[6], NULL, 0);
    unsigned char buf[4096]; memset(buf, 0, sizeof(buf));
    ct.timeout = 1000;
    ct.data = buf;
    if (argc > 7) {
        const char *h = argv[7];
        size_t n = strlen(h);
        if (n % 2) { fprintf(stderr, "hex must be even\n"); return 2; }
        for (size_t i = 0; i < n/2 && i < sizeof(buf); i++) {
            unsigned v; sscanf(h + 2*i, "%2x", &v); buf[i] = v;
        }
    }
    int r = ioctl(fd, USBDEVFS_CONTROL, &ct);
    if (r < 0) { perror("USBDEVFS_CONTROL"); printf("ret=%d\n", r); return 1; }
    printf("ret=%d:", r);
    for (int i = 0; i < r && i < 64; i++) printf(" %02x", buf[i]);
    printf("\n");
    close(fd);
    return 0;
}
