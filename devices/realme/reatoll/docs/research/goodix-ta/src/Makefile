# Makefile — Goodix TA clean-room reconstruction (documentation build)
#
# Clean-room reconstruction from binary analysis. NOT original source.
#
# This Makefile builds the reconstructed C files for documentation and
# review purposes only. The resulting objects CANNOT be loaded on the
# device — the TA is PAS-signed and only the original signed binary
# is accepted by the QSEE loader.
#
# Target: Realme 6 Pro (SM7125 "reatoll"), goodixfp TA
# Input SHA-256: 1720cffa5c2a7dc61f33b2db97c19d4b8a85ae28ef66d93e07ec2cab943c18af

CC      ?= gcc
CFLAGS  ?= -Wall -Wextra -std=c11 -fsyntax-only
INCLUDES = -I.

# Reconstructed source files
SRCS = cpl_memory.c \
       gf_spi.c \
       gf_crypto.c \
       gf_tee.c \
       gf_fingerlist.c \
       gf_ta_entry.c

# Header files
HDRS = goodix_ta_types.h \
       goodix_ta_qsee.h

.PHONY: all check clean

all: check

# Syntax-check all reconstruction files (no linking — external symbols
# like qsee_malloc are provided by the QSEE runtime, not by this build)
check: $(SRCS) $(HDRS)
	@echo "=== Goodix TA clean-room reconstruction — syntax check ==="
	@echo "Label: clean-room reconstruction from binary analysis"
	@echo "NOT original Goodix/Qualcomm source code."
	@for f in $(SRCS); do \
	    echo "  Checking $$f ..."; \
	    $(CC) $(CFLAGS) $(INCLUDES) $$f || exit 1; \
	done
	@echo "=== All files passed syntax check ==="

clean:
	rm -f *.o *.out
