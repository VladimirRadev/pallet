# Build hello for each QNX 8.0 CPU with qcc from the SDP.
# Run `source ~/qnx800/qnxsdp-env.sh` first; output goes to <arch>/hello.
ARCHES ?= x86_64 aarch64le

all: $(ARCHES:%=%/hello)

%/hello: hello.c
	mkdir -p $*
	qcc -Vgcc_nto$* -O2 -Wall -o $@ $<

clean:
	rm -rf $(ARCHES)

.PHONY: all clean
