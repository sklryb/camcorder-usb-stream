CC ?= gcc
CFLAGS ?= -O2 -Wall
all: camcap ctrl
camcap: camcap.c
	$(CC) $(CFLAGS) -o $@ $<
ctrl: ctrl.c
	$(CC) $(CFLAGS) -o $@ $<
clean:
	rm -f camcap ctrl
.PHONY: all clean
