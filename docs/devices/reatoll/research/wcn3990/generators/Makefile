# SPDX-License-Identifier: Apache-2.0
# WCN3990 structural data generators. Paths are relative to generators/.
# Local references and complete capture-specific JSON stay in ignored blobs/
# or another untracked local path. Default crnv21 output is all-zero and not
# deployable. Every available comparison in `make verify` fails on mismatch.

PYTHON ?= python3
BUILD_DIR := build
BOARD2_JSON ?= blobs/board-2-extracted.json
CRNV21_JSON ?=

.PHONY: all board-2 extract-board2 verify clean

all: $(BUILD_DIR)/firmware-5.bin $(BUILD_DIR)/crnv21.bin

board-2: $(BUILD_DIR)/board-2.bin

$(BUILD_DIR)/firmware-5.bin: gen_firmware_5.py
	@mkdir -p $(BUILD_DIR)
	$(PYTHON) gen_firmware_5.py $@

$(BUILD_DIR)/crnv21.bin: gen_crnv21.py crnv21_data.py
	@mkdir -p $(BUILD_DIR)
	env -u WCN3990_BD_ADDR -u WCN3990_CRNV21_JSON $(PYTHON) gen_crnv21.py $@

$(BUILD_DIR)/board-2.bin: gen_board2.py
	@test -f "$(BOARD2_JSON)" || { echo "error: set BOARD2_JSON to a local extracted board-2 JSON file"; exit 1; }
	@mkdir -p $(BUILD_DIR)
	$(PYTHON) gen_board2.py "$(BOARD2_JSON)" $@

extract-board2: extract_board2.py
	@test -f blobs/board-2.bin || { echo "error: place the local reference at blobs/board-2.bin"; exit 1; }
	$(PYTHON) extract_board2.py blobs/board-2.bin "$(BOARD2_JSON)"

verify: all
	@echo "=== Local reference comparison (no blobs are tracked) ==="
	@if [ -f blobs/firmware-5.bin ]; then \
		if cmp -s $(BUILD_DIR)/firmware-5.bin blobs/firmware-5.bin; then \
			echo "firmware-5.bin: BYTE-IDENTICAL"; \
		else \
			echo "firmware-5.bin: DIFFERS"; exit 1; \
		fi; \
	else \
		echo "firmware-5.bin: SKIPPED (local reference missing)"; \
	fi
	@if [ -n "$(CRNV21_JSON)" ]; then \
		test -f "$(CRNV21_JSON)" || { echo "error: CRNV21_JSON does not exist"; exit 1; }; \
		test -f blobs/crnv21.bin || { echo "error: local crnv21 reference is missing"; exit 1; }; \
		env -u WCN3990_BD_ADDR WCN3990_CRNV21_JSON="$(CRNV21_JSON)" $(PYTHON) gen_crnv21.py $(BUILD_DIR)/crnv21-local.bin || exit 1; \
		if cmp -s $(BUILD_DIR)/crnv21-local.bin blobs/crnv21.bin; then \
			echo "crnv21.bin: BYTE-IDENTICAL (complete local input)"; \
		else \
			echo "crnv21.bin: DIFFERS"; exit 1; \
		fi; \
	else \
		echo "crnv21.bin: SKIPPED (set CRNV21_JSON to a complete untracked local input)"; \
	fi
	@if [ -f $(BUILD_DIR)/board-2.bin ] && [ -f blobs/board-2.bin ]; then \
		if cmp -s $(BUILD_DIR)/board-2.bin blobs/board-2.bin; then \
			echo "board-2.bin: BYTE-IDENTICAL"; \
		else \
			echo "board-2.bin: DIFFERS"; exit 1; \
		fi; \
	else \
		echo "board-2.bin: SKIPPED (local JSON/output/reference required)"; \
	fi

clean:
	rm -rf $(BUILD_DIR)
