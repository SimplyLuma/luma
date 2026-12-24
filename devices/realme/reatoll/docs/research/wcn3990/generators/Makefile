PYTHON ?= python3
BUILD_DIR := ../build
DATA_DIR := data
GEN_DIR := generators
BLOBS_DIR := ../blobs

.PHONY: all verify clean

all: $(BUILD_DIR)/firmware-5.bin $(BUILD_DIR)/crnv21.bin $(BUILD_DIR)/board-2.bin

$(BUILD_DIR)/firmware-5.bin: $(GEN_DIR)/gen_firmware_5.py
	@mkdir -p $(BUILD_DIR)
	$(PYTHON) $(GEN_DIR)/gen_firmware_5.py $@

$(BUILD_DIR)/crnv21.bin: $(GEN_DIR)/gen_crnv21.py $(DATA_DIR)/crnv21_data.py
	@mkdir -p $(BUILD_DIR)
	$(PYTHON) $(GEN_DIR)/gen_crnv21.py $@

$(BUILD_DIR)/board-2.bin: $(GEN_DIR)/gen_board2.py $(DATA_DIR)/board-2-extracted.json
	@mkdir -p $(BUILD_DIR)
	$(PYTHON) $(GEN_DIR)/gen_board2.py $(DATA_DIR)/board-2-extracted.json $@

$(DATA_DIR)/board-2-extracted.json: $(GEN_DIR)/extract_board2.py $(BLOBS_DIR)/board-2.bin
	$(PYTHON) $(GEN_DIR)/extract_board2.py $(BLOBS_DIR)/board-2.bin $@

verify: all
	@echo "=== Verification ==="
	@cmp $(BUILD_DIR)/firmware-5.bin $(BLOBS_DIR)/firmware-5.bin && \
		echo "firmware-5.bin: BYTE-IDENTICAL" || echo "firmware-5.bin: DIFFERS"
	@cmp $(BUILD_DIR)/crnv21.bin $(BLOBS_DIR)/crnv21.bin && \
		echo "crnv21.bin: BYTE-IDENTICAL" || echo "crnv21.bin: DIFFERS"
	@cmp $(BUILD_DIR)/board-2.bin $(BLOBS_DIR)/board-2.bin && \
		echo "board-2.bin: BYTE-IDENTICAL" || echo "board-2.bin: DIFFERS"

clean:
	rm -rf $(BUILD_DIR)
	rm -f $(DATA_DIR)/board-2-extracted.json
