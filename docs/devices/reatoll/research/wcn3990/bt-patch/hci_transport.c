// SPDX-License-Identifier: GPL-2.0-only
/*
 * hci_transport.c — WCN3990 Bluetooth HCI H4 UART Transport Layer
 * =================================================================
 *
 * CLEAN-ROOM RECONSTRUCTION FROM BINARY ANALYSIS
 *
 * Target: Qualcomm WCN3990 Bluetooth controller (crbtfw21.tlv)
 * Transport: H4 UART (HCI UART Transport Layer)
 *
 * This file reconstructs the HCI H4 transport layer used by the
 * WCN3990 BT patch firmware. The H4 protocol is defined in the
 * Bluetooth Core Specification (Vol 4, Part A).
 *
 * H4 Packet Types:
 *   0x01 — HCI Command packet (host -> controller)
 *   0x02 — HCI ACL Data packet (bidirectional)
 *   0x03 — HCI SCO Data packet (bidirectional)
 *   0x04 — HCI Event packet (controller -> host)
 *   0x05 — HCI ISO Data packet (bidirectional, BT 5.2+)
 *
 * The WCN3990 uses a UART interface with the host (apps processor)
 * running at various baud rates (default 115200, up to 3-4 Mbps).
 * The firmware supports hardware flow control (RTS/CTS) and an
 * in-band sleep protocol for power management.
 *
 * PAS-LOCKED: This firmware cannot be loaded on production devices.
 * This code is for REVIEW and DOCUMENTATION purposes only.
 *
 * References:
 *   - Bluetooth Core Specification v5.0, Vol 4, Part A (H4)
 *   - Linux kernel drivers/bluetooth/hci_h4.c (GPL-2.0-or-later, public)
 *     Copyright (C) 2000-2001 Qualcomm Incorporated
 *     Copyright (C) 2002-2003 Maxim Krasnyansky <maxk@qualcomm.com>
 *     Copyright (C) 2004-2005 Marcel Holtmann <marcel@holtmann.org>
 *   - Linux kernel drivers/bluetooth/btqca.c (GPL-2.0-only, public)
 *     Copyright (c) 2015 The Linux Foundation. All rights reserved.
 *   - Binary analysis of crbtfw21.tlv (this project)
 */

#include <stdint.h>
#include <string.h>
#include <stdbool.h>

/* ==========================================================================
 * H4 PACKET TYPE DEFINITIONS
 * ========================================================================== */

#define H4_TYPE_COMMAND    0x01
#define H4_TYPE_ACL        0x02
#define H4_TYPE_SCO        0x03
#define H4_TYPE_EVENT      0x04
#define H4_TYPE_ISO        0x05

/* ==========================================================================
 * HCI PACKET HEADERS
 * ========================================================================== */

struct hci_command_hdr {
    uint16_t opcode;
    uint8_t  plen;
} __attribute__((packed));

struct hci_event_hdr {
    uint8_t  evt;
    uint8_t  plen;
} __attribute__((packed));

struct hci_acl_hdr {
    uint16_t handle;
    uint16_t dlen;
} __attribute__((packed));

struct hci_sco_hdr {
    uint16_t handle;
    uint8_t  dlen;
} __attribute__((packed));

struct hci_iso_hdr {
    uint16_t handle;
    uint16_t dlen;
} __attribute__((packed));

/* ==========================================================================
 * H4 TRANSPORT STATE
 * ==========================================================================
 *
 * Reconstructed from binary analysis. The WCN3990 firmware maintains
 * a receive state machine for H4 packet reassembly and a transmit
 * queue for outgoing packets.
 */

/* Receive state machine states */
enum h4_rx_state {
    H4_RX_STATE_TYPE = 0,     /* Waiting for packet type byte */
    H4_RX_STATE_HEADER,       /* Receiving packet header */
    H4_RX_STATE_PAYLOAD,      /* Receiving packet payload */
};

/* Maximum HCI packet sizes (from Bluetooth spec) */
#define HCI_MAX_CMD_SIZE   (3 + 255)    /* type + hdr + max params */
#define HCI_MAX_EVENT_SIZE (2 + 255)    /* type + hdr + max params */
#define HCI_MAX_ACL_SIZE   (4 + 1024)   /* type + hdr + max ACL */
#define HCI_MAX_SCO_SIZE   (3 + 255)    /* type + hdr + max SCO */
#define HCI_MAX_ISO_SIZE   (4 + 251)    /* type + hdr + max ISO */

#define H4_RX_BUF_SIZE     1060         /* Max packet + type byte */

struct h4_transport {
    /* Receive state */
    enum h4_rx_state rx_state;
    uint8_t  rx_buf[H4_RX_BUF_SIZE];
    uint16_t rx_count;          /* Bytes received in current state */
    uint16_t rx_expected;       /* Expected bytes for current state */
    uint8_t  rx_type;           /* Current packet type */

    /* Transmit state */
    uint8_t  tx_buf[H4_RX_BUF_SIZE];
    uint16_t tx_len;
    volatile uint8_t tx_busy;

    /* UART configuration */
    uint32_t baud_rate;
    uint8_t  flow_control;      /* 0=none, 1=RTS/CTS */
    uint8_t  inband_sleep;      /* In-band sleep protocol enabled */

    /* Statistics */
    uint32_t rx_packets;
    uint32_t tx_packets;
    uint32_t rx_errors;
    uint32_t tx_errors;

    /* Callback for received HCI packets */
    void (*rx_callback)(uint8_t type, const uint8_t *data, uint16_t len);
};

static struct h4_transport g_h4;

/* ==========================================================================
 * EXTERNAL HARDWARE INTERFACE
 * ==========================================================================
 *
 * These functions are implemented by the UART driver / hardware
 * abstraction layer. In the WCN3990 firmware, these map to:
 *   - UART register access (read/write FIFO, status, control)
 *   - DMA controller for high-speed transfers
 *   - Interrupt controller for RX/TX interrupts
 *
 * For this clean-room reconstruction, they are declared as external
 * functions to be provided by the platform integration layer.
 */

/* Hardware UART interface — to be provided by platform */
extern void     uart_hw_init(uint32_t baud_rate, uint8_t flow_control);
extern int      uart_hw_read(uint8_t *buf, uint16_t len);
extern int      uart_hw_write(const uint8_t *buf, uint16_t len);
extern uint32_t uart_hw_get_status(void);
extern void     uart_hw_set_baud(uint32_t baud_rate);
extern void     uart_hw_enable_rx_irq(void);
extern void     uart_hw_disable_rx_irq(void);
extern void     uart_hw_enable_tx_irq(void);
extern void     uart_hw_disable_tx_irq(void);

/* HCI command dispatcher (from hci_commands.c) */
extern uint8_t hci_dispatch_command(const uint8_t *packet, uint16_t length,
                                     uint8_t *response, uint16_t *resp_len);

/* ==========================================================================
 * H4 RECEIVE STATE MACHINE
 * ==========================================================================
 *
 * The H4 receive state machine reassembles HCI packets from the UART
 * byte stream. The state machine is:
 *
 *   TYPE -> HEADER -> PAYLOAD -> (process) -> TYPE -> ...
 *
 * Binary analysis notes:
 *   - The RX state machine in the original firmware is interrupt-driven
 *   - Buffer sizes match the HCI specifications for each packet type
 *   - The WCN3990 supports all 5 H4 packet types (cmd, ACL, SCO, event, ISO)
 */

/*
 * h4_rx_process_byte - Process a single received byte
 *
 * Called from the UART RX interrupt handler for each received byte.
 * Implements the H4 packet reassembly state machine.
 */
static void h4_rx_process_byte(uint8_t byte)
{
    switch (g_h4.rx_state) {
    case H4_RX_STATE_TYPE:
        /* First byte is the H4 packet type */
        g_h4.rx_type = byte;
        g_h4.rx_buf[0] = byte;
        g_h4.rx_count = 1;

        /* Determine header size based on packet type */
        switch (byte) {
        case H4_TYPE_COMMAND:
            g_h4.rx_expected = sizeof(struct hci_command_hdr);
            break;
        case H4_TYPE_ACL:
            g_h4.rx_expected = sizeof(struct hci_acl_hdr);
            break;
        case H4_TYPE_SCO:
            g_h4.rx_expected = sizeof(struct hci_sco_hdr);
            break;
        case H4_TYPE_EVENT:
            g_h4.rx_expected = sizeof(struct hci_event_hdr);
            break;
        case H4_TYPE_ISO:
            g_h4.rx_expected = sizeof(struct hci_iso_hdr);
            break;
        default:
            /* Invalid packet type — resync */
            g_h4.rx_errors++;
            g_h4.rx_state = H4_RX_STATE_TYPE;
            g_h4.rx_count = 0;
            return;
        }
        g_h4.rx_state = H4_RX_STATE_HEADER;
        break;

    case H4_RX_STATE_HEADER:
        /* Receiving packet header */
        if (g_h4.rx_count < H4_RX_BUF_SIZE) {
            g_h4.rx_buf[g_h4.rx_count++] = byte;
        }

        if (g_h4.rx_count >= 1 + g_h4.rx_expected) {
            /* Header complete — determine payload length */
            uint16_t payload_len = 0;

            switch (g_h4.rx_type) {
            case H4_TYPE_COMMAND: {
                const struct hci_command_hdr *hdr =
                    (const struct hci_command_hdr *)&g_h4.rx_buf[1];
                payload_len = hdr->plen;
                break;
            }
            case H4_TYPE_ACL: {
                const struct hci_acl_hdr *hdr =
                    (const struct hci_acl_hdr *)&g_h4.rx_buf[1];
                payload_len = hdr->dlen;
                break;
            }
            case H4_TYPE_SCO: {
                const struct hci_sco_hdr *hdr =
                    (const struct hci_sco_hdr *)&g_h4.rx_buf[1];
                payload_len = hdr->dlen;
                break;
            }
            case H4_TYPE_EVENT: {
                const struct hci_event_hdr *hdr =
                    (const struct hci_event_hdr *)&g_h4.rx_buf[1];
                payload_len = hdr->plen;
                break;
            }
            case H4_TYPE_ISO: {
                const struct hci_iso_hdr *hdr =
                    (const struct hci_iso_hdr *)&g_h4.rx_buf[1];
                payload_len = hdr->dlen & 0x3fff;  /* 14 bits */
                break;
            }
            }

            if (payload_len > 0) {
                g_h4.rx_expected = payload_len;
                g_h4.rx_state = H4_RX_STATE_PAYLOAD;
            } else {
                /* No payload — process packet immediately */
                g_h4.rx_state = H4_RX_STATE_TYPE;
                if (g_h4.rx_callback) {
                    g_h4.rx_callback(g_h4.rx_type,
                                     &g_h4.rx_buf[1],
                                     g_h4.rx_count - 1);
                }
                g_h4.rx_packets++;
                g_h4.rx_count = 0;
            }
        }
        break;

    case H4_RX_STATE_PAYLOAD:
        /* Receiving packet payload */
        if (g_h4.rx_count < H4_RX_BUF_SIZE) {
            g_h4.rx_buf[g_h4.rx_count++] = byte;
        }

        if (g_h4.rx_count >= 1 + g_h4.rx_expected +
            (g_h4.rx_type == H4_TYPE_COMMAND ? sizeof(struct hci_command_hdr) :
             g_h4.rx_type == H4_TYPE_ACL ? sizeof(struct hci_acl_hdr) :
             g_h4.rx_type == H4_TYPE_SCO ? sizeof(struct hci_sco_hdr) :
             g_h4.rx_type == H4_TYPE_EVENT ? sizeof(struct hci_event_hdr) :
             sizeof(struct hci_iso_hdr))) {
            /* Packet complete — process it */
            g_h4.rx_state = H4_RX_STATE_TYPE;

            /* Calculate total header+payload size */
            uint16_t hdr_size = (g_h4.rx_type == H4_TYPE_COMMAND) ? sizeof(struct hci_command_hdr) :
                               (g_h4.rx_type == H4_TYPE_ACL) ? sizeof(struct hci_acl_hdr) :
                               (g_h4.rx_type == H4_TYPE_SCO) ? sizeof(struct hci_sco_hdr) :
                               (g_h4.rx_type == H4_TYPE_EVENT) ? sizeof(struct hci_event_hdr) :
                               sizeof(struct hci_iso_hdr);

            if (g_h4.rx_callback) {
                g_h4.rx_callback(g_h4.rx_type,
                                 &g_h4.rx_buf[1],
                                 hdr_size + g_h4.rx_expected);
            }
            g_h4.rx_packets++;
            g_h4.rx_count = 0;
        }
        break;
    }
}

/*
 * h4_uart_rx_irq - UART RX interrupt handler
 *
 * Called when the UART receives data. Reads available bytes from
 * the hardware FIFO and feeds them to the H4 state machine.
 *
 * In the original firmware, this is a top-half/bottom-half interrupt
 * handler: the ISR reads bytes into a ring buffer, and a task processes
 * them. For simplicity, this reconstruction processes bytes directly.
 */
void h4_uart_rx_irq(void)
{
    uint8_t buf[64];
    int n;

    while ((n = uart_hw_read(buf, sizeof(buf))) > 0) {
        for (int i = 0; i < n; i++) {
            h4_rx_process_byte(buf[i]);
        }
    }
}

/* ==========================================================================
 * H4 TRANSMIT
 * ==========================================================================
 *
 * The H4 transmit path sends HCI event and data packets to the host.
 * In the original firmware, TX is handled by:
 *   1. HCI layer queues a packet
 *   2. H4 layer prepends the packet type byte
 *   3. UART driver transmits via FIFO or DMA
 *   4. TX complete interrupt signals the HCI layer
 */

/*
 * h4_send_packet - Send an H4 packet to the host
 *
 * Prepends the H4 packet type byte and transmits via UART.
 *
 * Parameters:
 *   type - H4 packet type (H4_TYPE_EVENT, H4_TYPE_ACL, etc.)
 *   data - Packet data (header + payload, without type byte)
 *   len  - Length of data
 *
 * Returns:
 *   0 on success, -1 on error
 */
int h4_send_packet(uint8_t type, const uint8_t *data, uint16_t len)
{
    if (g_h4.tx_busy) {
        return -1;  /* TX busy */
    }

    if (len + 1 > sizeof(g_h4.tx_buf)) {
        g_h4.tx_errors++;
        return -1;
    }

    /* Build H4 packet: type byte + data */
    g_h4.tx_buf[0] = type;
    memcpy(&g_h4.tx_buf[1], data, len);
    g_h4.tx_len = len + 1;
    g_h4.tx_busy = 1;

    /* Transmit via UART hardware */
    int ret = uart_hw_write(g_h4.tx_buf, g_h4.tx_len);

    g_h4.tx_busy = 0;

    if (ret < 0) {
        g_h4.tx_errors++;
        return -1;
    }

    g_h4.tx_packets++;
    return 0;
}

/*
 * h4_send_event - Send an HCI event packet to the host
 *
 * Convenience wrapper for sending HCI events.
 */
int h4_send_event(uint8_t evt_code, const uint8_t *params, uint8_t plen)
{
    uint8_t buf[2 + 255];

    struct hci_event_hdr *hdr = (struct hci_event_hdr *)buf;
    hdr->evt = evt_code;
    hdr->plen = plen;

    if (plen > 0 && params != NULL) {
        memcpy(&buf[2], params, plen);
    }

    return h4_send_packet(H4_TYPE_EVENT, buf, 2 + plen);
}

/*
 * h4_send_cmd_complete - Send a Command Complete event
 *
 * Convenience wrapper for the most common HCI event.
 */
int h4_send_cmd_complete(uint8_t ncmd, uint16_t opcode,
                          const uint8_t *ret_params, uint8_t ret_len)
{
    uint8_t buf[3 + 255];

    buf[0] = ncmd;
    buf[1] = opcode & 0xff;
    buf[2] = (opcode >> 8) & 0xff;

    if (ret_len > 0 && ret_params != NULL) {
        memcpy(&buf[3], ret_params, ret_len);
    }

    return h4_send_event(HCI_EVT_COMMAND_COMPLETE, buf, 3 + ret_len);
}

/* ==========================================================================
 * H4 TRANSPORT INITIALIZATION
 * ==========================================================================
 */

/*
 * h4_transport_init - Initialize the H4 transport layer
 *
 * Called from the patch entry point during controller startup.
 *
 * Parameters:
 *   baud_rate    - UART baud rate (default 115200)
 *   flow_control - 0=none, 1=RTS/CTS hardware flow control
 *   rx_cb        - Callback for received HCI packets
 */
void h4_transport_init(uint32_t baud_rate, uint8_t flow_control,
                        void (*rx_cb)(uint8_t type, const uint8_t *data, uint16_t len))
{
    memset(&g_h4, 0, sizeof(g_h4));

    g_h4.rx_state = H4_RX_STATE_TYPE;
    g_h4.baud_rate = baud_rate;
    g_h4.flow_control = flow_control;
    g_h4.rx_callback = rx_cb;

    /* Initialize UART hardware */
    uart_hw_init(baud_rate, flow_control);
    uart_hw_enable_rx_irq();
}

/*
 * h4_transport_set_baud - Change UART baud rate
 *
 * Called when the host requests a baud rate change via the
 * HCI_VS_QCA_SET_UART_BAUD vendor command.
 */
void h4_transport_set_baud(uint32_t baud_rate)
{
    g_h4.baud_rate = baud_rate;
    uart_hw_set_baud(baud_rate);
}

/* ==========================================================================
 * HCI PACKET ROUTING
 * ==========================================================================
 *
 * When a complete HCI packet is received, it is routed to the
 * appropriate handler based on the packet type:
 *
 *   H4_TYPE_COMMAND -> HCI command dispatcher (hci_commands.c)
 *   H4_TYPE_ACL     -> L2CAP layer (in ROM, not reconstructed)
 *   H4_TYPE_SCO     -> Audio subsystem (in ROM, not reconstructed)
 *   H4_TYPE_EVENT   -> (events are controller->host only, ignore)
 *   H4_TYPE_ISO     -> ISO data path (in ROM, not reconstructed)
 */

/*
 * h4_default_rx_callback - Default HCI packet router
 *
 * This is the default callback registered with the H4 transport.
 * It routes received packets to the appropriate subsystem.
 */
void h4_default_rx_callback(uint8_t type, const uint8_t *data, uint16_t len)
{
    switch (type) {
    case H4_TYPE_COMMAND: {
        /* Route HCI command to command dispatcher */
        uint8_t response[260];
        uint16_t resp_len = 0;

        uint8_t status = hci_dispatch_command(data, len, response, &resp_len);

        if (resp_len > 0) {
            /* Send Command Complete event with response */
            h4_send_event(HCI_EVT_COMMAND_COMPLETE, response, resp_len);
        } else if (status != 0) {
            /* Send Command Status event for errors */
            uint8_t cs_params[4];
            cs_params[0] = status;
            cs_params[1] = 1;  /* ncmd */
            cs_params[2] = data[0];  /* opcode low */
            cs_params[3] = data[1];  /* opcode high */
            h4_send_event(HCI_EVT_COMMAND_STATUS, cs_params, 4);
        }
        break;
    }

    case H4_TYPE_ACL:
        /* ACL data would be routed to L2CAP (in ROM) */
        /* Not reconstructed in this clean-room implementation */
        break;

    case H4_TYPE_SCO:
        /* SCO data would be routed to audio subsystem (in ROM) */
        /* Not reconstructed in this clean-room implementation */
        break;

    case H4_TYPE_ISO:
        /* ISO data would be routed to ISO data path (in ROM) */
        /* Not reconstructed in this clean-room implementation */
        break;

    default:
        /* Unknown packet type */
        break;
    }
}

/* ==========================================================================
 * IN-BAND SLEEP PROTOCOL (Qualcomm specific)
 * ==========================================================================
 *
 * The WCN3990 supports an in-band sleep protocol where the host and
 * controller exchange sleep/wake indications via special HCI packets
 * on the UART. This allows the UART to be powered down during sleep.
 *
 * From NVM tag 17 (HCI transport params), byte 0 bit 7 (0x80) indicates
 * in-band sleep is enabled. The kernel driver sets this bit.
 *
 * Sleep protocol bytes (Qualcomm specific):
 *   0xF0 — Host sleep indication (host -> controller)
 *   0xF1 — Controller wake indication (controller -> host)
 *   0xF2 — Host wake indication (host -> controller)
 *   0xF3 — Controller sleep indication (controller -> host)
 */

#define QCA_SLEEP_BYTE_HOST_SLEEP   0xF0
#define QCA_SLEEP_BYTE_CONT_WAKE    0xF1
#define QCA_SLEEP_BYTE_HOST_WAKE    0xF2
#define QCA_SLEEP_BYTE_CONT_SLEEP   0xF3

/*
 * h4_handle_sleep_byte - Handle in-band sleep protocol bytes
 *
 * Returns true if the byte was a sleep protocol byte (and was handled).
 */
bool h4_handle_sleep_byte(uint8_t byte)
{
    if (!g_h4.inband_sleep) {
        return false;
    }

    switch (byte) {
    case QCA_SLEEP_BYTE_HOST_SLEEP:
        /* Host is going to sleep — allow controller to sleep */
        break;
    case QCA_SLEEP_BYTE_HOST_WAKE:
        /* Host is waking up — wake controller */
        break;
    case QCA_SLEEP_BYTE_CONT_WAKE:
    case QCA_SLEEP_BYTE_CONT_SLEEP:
        /* These are controller->host, should not be received */
        break;
    default:
        return false;
    }

    return true;
}
