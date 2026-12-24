/*
 * gf_template.h — Fingerprint template format definitions
 *
 * Clean-room reconstruction from binary analysis. NOT original source.
 *
 * Target: Realme 6 Pro (SM7125 "reatoll"), goodixfp TA
 * Input SHA-256: 1720cffa5c2a7dc61f33b2db97c19d4b8a85ae28ef66d93e07ec2cab943c18af
 *
 * Functions:
 *   EncodeFingerTemplate @ raw 0xd0c2c (Ghidra 0xe0c2c) — 3476 bytes
 *   DecodeFingerTemplate @ raw 0xd1d94 (Ghidra 0xe1d94) — 8100 bytes
 *   SizeofFingerTemplate @ raw 0xd4b7c
 *
 * ---------------------------------------------------------------------------
 * TEMPLATE FORMAT OVERVIEW
 * ---------------------------------------------------------------------------
 *
 * The fingerprint template uses a TLV (Tag-Length-Value) serialization
 * format with CRC-32 integrity protection. The format was recovered from
 * Ghidra decompilation of EncodeFingerTemplate and DecodeFingerTemplate.
 *
 * Encoded layout:
 *
 *   Offset  Size  Field
 *   ------  ----  ---------------------------------------------
 *   0       1     Magic byte: 0x87
 *   1       4     CRC-32 of data from offset 10 to end
 *   5       1     Marker byte: 0x86
 *   6       4     Total encoded length (from offset 10)
 *   10      1     TLV: tag 0x81, then 4-byte version/magic (0x2e1503)
 *   15      1     TLV: tag 0x88, then 4-byte field (param_4[0])
 *   20      1     TLV: tag 0x89, then 4-byte field (param_4[1])
 *   25      1     TLV: tag 0x98, then 4-byte field (param_4[2]) — algo type
 *   30      1     TLV: tag 0x9a, then 4-byte field (param_4[4])
 *   35      1     TLV: tag 0x9b, then 4-byte field (param_4[3])
 *   40      1     TLV: tag 0x91, then 4-byte field (param_4[9]) — count
 *   45      1     TLV: tag 0x97, then 4-byte field (param_4[10])
 *   50      1     TLV: tag 0x92, then 4-byte field (param_4[11])
 *   55      1     TLV: tag 0x9e, then 4-byte field (max feature size)
 *   60      1     TLV: tag 0x9f, then 4-byte field (param_4[8])
 *   65      1     TLV: tag 0x9c, then 4-byte field (param_4[5])
 *   70      1     TLV: tag 0x9d, then 4-byte field (param_4[6])
 *   75      1     TLV: tag 0xfa, then 4-byte field (param_4[0x233e])
 *   80      1     TLV: tag 0xfb, then 4-byte field (param_4[0x233f])
 *   85      ...   Feature data blocks (tag 0x95 ...)
 *   ...     ...   Additional TLV records (tags 0x93, 0xf2-0xf5, 0x94,
 *                 0xa1-0xa4, 0xaa, 0xac, 0xab, 0xa5-0xa8)
 *
 * Each TLV record is: [1-byte tag][4-byte little-endian value]
 * For variable-length records: [1-byte tag][4-byte length][data...]
 *
 * ---------------------------------------------------------------------------
 * CRC-32
 * ---------------------------------------------------------------------------
 *
 * The template is protected by a CRC-32 using polynomial 0x4C11DB7
 * (CRC-32/MPEG-2 variant). The CRC table is generated at runtime by
 * FUN_000e1ac0 @ 0xe1ac0 and the CRC is computed by b0vk3g6X8RjMs @ 0xe1b3c.
 *
 * CRC coverage: from offset 10 (after the 10-byte header) to end of data.
 * The CRC value is stored at offset 1 (4 bytes, little-endian).
 *
 * ---------------------------------------------------------------------------
 * DECODE VALIDATION
 * ---------------------------------------------------------------------------
 *
 * DecodeFingerTemplate performs the following validation:
 *   1. First byte must be 0x87 (else return 0xffff0006)
 *   2. Byte at offset 5 must be 0x86 (else return 0xffff0006)
 *   3. CRC check: computed CRC must match stored CRC (else 0xffff0006)
 *   4. Byte at offset 10 must be 0x81 (else 0xffff0006)
 *   5. Version field must be <= 0x2e1503 (else 0xffff0007)
 *   6. Various tag bytes must match expected values
 *
 * Error codes:
 *   0xffff0002 — memory allocation failure
 *   0xffff0006 — format/validation error
 *   0xffff0007 — version/parameter out of range
 *   0x80000002 — invalid argument (NULL pointer)
 */

#ifndef GF_TEMPLATE_H
#define GF_TEMPLATE_H

#include "goodix_ta_types.h"

/* ---- Template magic and marker bytes ---- */
#define GF_TEMPLATE_MAGIC          0x87
#define GF_TEMPLATE_MARKER         0x86
#define GF_TEMPLATE_VERSION_TAG    0x81
#define GF_TEMPLATE_VERSION_MAGIC  0x2e1503

/* ---- TLV Tag bytes (from EncodeFingerTemplate decompilation) ---- */
#define GF_TAG_VERSION             0x81    /* Template version/magic */
#define GF_TAG_FIELD_00            0x88    /* param_4[0] */
#define GF_TAG_FIELD_01            0x89    /* param_4[1] */
#define GF_TAG_ALGO_TYPE           0x98    /* param_4[2] — algorithm type */
#define GF_TAG_FIELD_04            0x9a    /* param_4[4] */
#define GF_TAG_FIELD_03            0x9b    /* param_4[3] */
#define GF_TAG_FEATURE_COUNT       0x91    /* param_4[9] — feature block count */
#define GF_TAG_FIELD_10            0x97    /* param_4[10] */
#define GF_TAG_FIELD_11            0x92    /* param_4[11] */
#define GF_TAG_MAX_FEATURE_SIZE    0x9e    /* max feature data size */
#define GF_TAG_FIELD_08            0x9f    /* param_4[8] */
#define GF_TAG_FIELD_05            0x9c    /* param_4[5] */
#define GF_TAG_FIELD_06            0x9d    /* param_4[6] */
#define GF_TAG_FIELD_233E          0xfa    /* param_4[0x233e] */
#define GF_TAG_FIELD_233F          0xfb    /* param_4[0x233f] */

/* Feature block tags */
#define GF_TAG_FEATURE_BLOCK       0x95    /* Start of feature data block */
#define GF_TAG_FEAT_SUB_1          0xb2    /* Feature sub-field (piVar13[2]) */
#define GF_TAG_FEAT_SUB_2          0xcf    /* Feature sub-field (piVar13[3]) */
#define GF_TAG_FEAT_DATA           0xce    /* Feature raw data */
#define GF_TAG_FEAT_FLAG           0xcd    /* Feature flag (if piVar13[4] != 0) */
#define GF_TAG_FEAT_SUB_38         0xb3    /* piVar13[0x38] */
#define GF_TAG_FEAT_POINTS         0xb4    /* Minutiae points array */
#define GF_TAG_FEAT_SUB_3A         0xb5    /* piVar13[0x3a] */
#define GF_TAG_FEAT_SUB_3B         0xb6    /* piVar13[0x3b] */
#define GF_TAG_FEAT_SUB_3C         0xb7    /* piVar13[0x3c] */
#define GF_TAG_FEAT_SUB_3D         0xb8    /* piVar13[0x3d] */
#define GF_TAG_FEAT_SUB_3E         0xb9    /* piVar13[0x3e] */
#define GF_TAG_FEAT_SUB_3F         0xba    /* piVar13[0x3f] */
#define GF_TAG_FEAT_SUB_40         0xbb    /* piVar13[0x40] */
#define GF_TAG_FEAT_SUB_41         0xbc    /* piVar13[0x41] */
#define GF_TAG_FEAT_SUB_42         0xbd    /* piVar13[0x42] */
#define GF_TAG_FEAT_SUB_43         0xbe    /* piVar13[0x43] */
#define GF_TAG_FEAT_SUB_47         0xc0    /* piVar13[0x47] */
#define GF_TAG_FEAT_SUB_48         0xc7    /* piVar13[0x48] (optional) */

/* Minutiae/point record tags (FUN_000e19c0) */
#define GF_TAG_POINT_RECORD        0x96    /* Point record start */
#define GF_TAG_POINT_IDX           0xe3    /* Point index (param_9) */
#define GF_TAG_POINT_X             0xe1    /* X coordinate (param_2) */
#define GF_TAG_POINT_Y             0xe4    /* Y coordinate (param_3) */
#define GF_TAG_POINT_DIR           0xe5    /* Direction (param_4) */
#define GF_TAG_POINT_QUALITY       0xe6    /* Quality (param_5) */
#define GF_TAG_POINT_TYPE          0xe7    /* Type (param_6) */
#define GF_TAG_POINT_SUB7          0xe8    /* Sub-field (param_7) */
#define GF_TAG_POINT_SUB8          0xe9    /* Sub-field (param_8) */

/* Trailer tags */
#define GF_TAG_TRAILER_START       0x93    /* Trailer section start */
#define GF_TAG_TRAILER_F2          0xf2    /* param_4[0x21c5] */
#define GF_TAG_TRAILER_F3          0xf3    /* param_4[0x21c6] */
#define GF_TAG_TRAILER_F4          0xf4    /* param_4[0x21c7] */
#define GF_TAG_TRAILER_F5          0xf5    /* param_4[0x21c8] */
#define GF_TAG_TRAILER_94          0x94    /* Trailer marker */
#define GF_TAG_DATA_A1             0xa1    /* 200-byte data block (param_4+0x21c9) */
#define GF_TAG_DATA_A2             0xa2    /* param_4[0x21fb] */
#define GF_TAG_DATA_A3             0xa3    /* 64-byte data block (param_4+0x21fc) */
#define GF_TAG_DATA_A4             0xa4    /* 1024-byte data block (param_4+0x220c) */
#define GF_TAG_DATA_AA             0xaa    /* param_4[0x230c] */
#define GF_TAG_DATA_AC             0xac    /* param_4[0x230d] */
#define GF_TAG_DATA_AB             0xab    /* param_4[0x230e] */
#define GF_TAG_DATA_A5             0xa5    /* param_4[0x230f] */
#define GF_TAG_DATA_A6             0xa6    /* param_4[0x2310] */
#define GF_TAG_DATA_A7             0xa7    /* param_4[0x2311] */
#define GF_TAG_DATA_A8             0xa8    /* param_4[0x2312] */

/* Nested structure tags (FUN_000e5420) */
#define GF_TAG_NESTED_START        0xc1    /* Nested record: field[0] */
#define GF_TAG_NESTED_F1           0xc2    /* Nested record: field[1] */
#define GF_TAG_NESTED_F2           0xc3    /* Nested record: field[2] */
#define GF_TAG_NESTED_F4           0xc4    /* Nested record: field[4] */
#define GF_TAG_NESTED_DATA         0xc5    /* Nested record: variable data */

/* ---- Decode error codes ---- */
#define GF_DECODE_OK               0x00000000
#define GF_DECODE_ERR_ALLOC        0xffff0002  /* Memory allocation failed */
#define GF_DECODE_ERR_FORMAT       0xffff0006  /* Format/validation error */
#define GF_DECODE_ERR_RANGE        0xffff0007  /* Version/param out of range */
#define GF_DECODE_ERR_INVALID_ARG  0x80000002  /* NULL pointer argument */

/* ---- Template header size ---- */
#define GF_TEMPLATE_HEADER_SIZE    10      /* magic(1) + crc(4) + marker(1) + len(4) */

/* ---- Decoded template buffer size ---- */
#define GF_TEMPLATE_DECODED_SIZE   0x8d00  /* 36096 bytes (from cpl_malloc in Decode) */

/* ---- CRC-32 polynomial ---- */
#define GF_CRC32_POLY              0x04C11DB7

/* ---------------------------------------------------------------------------
 * Minutiae point structure (in-memory representation)
 * ---------------------------------------------------------------------------
 * Each minutiae point in the feature data is 0x3c (60) bytes in the
 * source format. When encoded, points are packed into 0x20 (32) bytes
 * or 0x1c (28) bytes depending on the algorithm type.
 *
 * Source point layout (60 bytes, from DecodeFingerTemplate):
 *   +0x00: u16  x_coordinate
 *   +0x02: u16  y_coordinate  (partially — see encoding logic)
 *   +0x04: u16  direction/angle
 *   +0x06: i16  quality/type (signed, encoded as (val >> 8) or ((-val >> 8) + 0x80))
 *   +0x10: 24 bytes  additional feature data
 *   +0x28: i32  extra field 1
 *   +0x2c: i32  extra field 2
 */

typedef struct {
    u16 x;              /* X coordinate */
    u16 y;              /* Y coordinate */
    u16 direction;      /* Direction/angle */
    i16 quality;        /* Quality metric (signed) */
    u8  data[24];       /* Additional feature data */
    i32 extra1;         /* Extra field 1 */
    i32 extra2;         /* Extra field 2 */
    /* ... padding to 60 bytes ... */
} gf_minutiae_point_t;

/* ---------------------------------------------------------------------------
 * Feature block structure (in-memory)
 * ---------------------------------------------------------------------------
 * Each feature block (referenced by param_4[0xc + i]) contains:
 *   +0x00: i32  width
 *   +0x04: i32  height
 *   +0x08: i32  (field 2 — encoded as tag 0xb2)
 *   +0x0c: i32  (field 3 — encoded as tag 0xcf)
 *   +0x10: i32  flags (if != 0, tag 0xcd is emitted)
 *   +0x14: data area (width * height bytes, packed)
 *   +0xe0: i32  feature data size (used for max calculation)
 *   +0xec: i32  point data offset
 *   +0x38: i32  point count (piVar13[0x38])
 *   +0x39: i32  point data pointer (piVar13[0x39])
 *   +0x3a-0x48: additional fields (tags 0xb5-0xc7)
 */

typedef struct {
    i32 width;          /* +0x00 */
    i32 height;         /* +0x04 */
    i32 field2;         /* +0x08 — tag 0xb2 */
    i32 field3;         /* +0x0c — tag 0xcf */
    i32 flags;          /* +0x10 — tag 0xcd if != 0 */
    /* +0x14: packed image data */
    /* ... */
    i32 data_size;      /* +0xe0 */
    i32 point_offset;   /* +0xec */
    i32 point_count;    /* +0x38 (in sub-struct) */
    void *point_data;   /* +0x39 (in sub-struct) */
    /* +0x3a-0x48: additional scalar fields */
} gf_feature_block_t;

/* ---------------------------------------------------------------------------
 * Template encode/decode function prototypes
 * ---------------------------------------------------------------------------
 *
 * The actual prototypes are reconstructed from the Ghidra decompilation
 * parameter usage. The «param_4» argument is a large structure (offsets
 * up to 0x2312 are accessed) representing the complete fingerprint
 * feature set.
 */

/*
 * EncodeFingerTemplate @ 0xd0c2c
 *
 * Serializes an in-memory fingerprint template into the TLV storage format.
 *
 * Parameters (reconstructed):
 *   param_1 (out, optional): receives pointer to end of encoded data
 *   param_2 (out):           output buffer for encoded template
 *   param_3 (out):           receives total encoded length
 *   param_4 (in):            source template structure (large, ~0x2318 bytes)
 *
 * Returns: NULL on success, &DAT_80000002 on invalid arguments.
 */
u8 *EncodeFingerTemplate(u32 *param_1, u8 *param_2, u32 *param_3, u32 *param_4);

/*
 * DecodeFingerTemplate @ 0xd1d94
 *
 * Deserializes a stored template back into in-memory form.
 * Performs CRC validation and format checking.
 *
 * Parameters (reconstructed):
 *   param_1 (in/out): pointer to encoded data pointer (advanced during parse)
 *   param_2 (in/out): pointer to remaining size (decremented during parse)
 *   param_3 (out):    receives pointer to allocated decoded template (0x8d00 bytes)
 *   param_4 (in, optional): maximum allowed size for some fields
 *
 * Returns: 0 on success, negative error code on failure.
 */
u32 DecodeFingerTemplate(u32 *param_1, u32 *param_2, u32 *param_3, u32 *param_4);

/*
 * SizeofFingerTemplate @ 0xd4b7c
 *
 * Computes the serialized size of a template without encoding it.
 */
u32 SizeofFingerTemplate(u32 *param_1);

/* ---------------------------------------------------------------------------
 * CRC-32 functions
 * ---------------------------------------------------------------------------
 */

/*
 * FUN_000e1ac0 @ 0xe1ac0 — Generate CRC-32 lookup table (256 entries)
 * Uses polynomial 0x04C11DB7.
 */
void gf_crc32_init_table(u32 *table);

/*
 * b0vk3g6X8RjMs @ 0xe1b3c — Compute CRC-32 over a buffer
 *
 * Parameters:
 *   data   — input buffer
 *   table  — CRC lookup table (from gf_crc32_init_table)
 *   len    — number of bytes to process
 *
 * Returns: CRC-32 value (complemented)
 */
u32 gf_crc32_compute(const u8 *data, const u32 *table, u32 len);

#endif /* GF_TEMPLATE_H */
