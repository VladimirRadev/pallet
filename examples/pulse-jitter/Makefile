# Build pulse-jitter for each QNX 8.0 CPU with qcc from the SDP.
# Run `source ~/qnx800/qnxsdp-env.sh` first; output goes to <arch>/pulse-jitter.
ARCHES ?= x86_64 aarch64le

all: $(ARCHES:%=%/pulse-jitter)

%/pulse-jitter: pulse_jitter.c
	mkdir -p $*
	qcc -Vgcc_nto$* -O2 -Wall -o $@ $<

clean:
	rm -rf $(ARCHES)

.PHONY: all clean
