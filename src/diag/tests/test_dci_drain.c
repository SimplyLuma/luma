// SPDX-License-Identifier: BSD-3-Clause
/*
 * Focused regression tests for the H4/QRTR dci_cmd_fd drain fix in
 * router/peripheral-qrtr.c.
 *
 * The unit under test is #included directly; its external dependencies
 * (libqrtr, the watch loop, the diag core) are replaced with recording
 * mocks, so the tests run without a phone, without kernel QRTR support and
 * without linking libqrtr.  Synthetic QRTR v1 frames (32-byte packed header,
 * see kernel net/qrtr/af_qrtr.c struct qrtr_hdr_v1) are pushed through real
 * socketpair() datagram sockets, which behave like QRTR datagram sockets for
 * recvfrom() purposes.
 *
 * Build/run: ./run-tests.sh  (needs a C compiler plus the libqrtr and kernel
 * UAPI headers, e.g. the qrtr-devel package inside the kitbuilder chroot).
 */

#include <assert.h>
#include <endian.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <unistd.h>

#include <libqrtr.h>        /* struct qrtr_packet, sockaddr_qrtr, QRTR_TYPE_* (via linux/qrtr.h) */
#include "../router/diag.h" /* struct peripheral, list_head, watch_flow, queue_push/hdlc_enqueue protos */

/* ------------------------------------------------------------------ *
 * Recording mocks for libqrtr (signatures match <libqrtr.h>)
 * ------------------------------------------------------------------ */
#define MAX_PAIRS 64
static int pair_fd[MAX_PAIRS];   /* fd returned by qrtr_open */
static int pair_peer[MAX_PAIRS]; /* peer end, for the test to write into */
static int npairs;

static int peer_for(int fd)
{
	int i;
	for (i = 0; i < npairs; i++)
		if (pair_fd[i] == fd)
			return pair_peer[i];
	return -1;
}

int qrtr_open(int rport)
{
	int sv[2];
	(void)rport;
	assert(npairs < MAX_PAIRS);
	assert(socketpair(AF_UNIX, SOCK_DGRAM, 0, sv) == 0);
	pair_fd[npairs] = sv[0];
	pair_peer[npairs] = sv[1];
	npairs++;
	return sv[0];
}

struct publish_call {
	int fd;
	uint32_t service;
	uint16_t version;
	uint16_t instance;
};
static struct publish_call publishes[128];
static int npublishes;
static struct publish_call lookups[128];
static int nlookups;

int qrtr_publish(int sock, uint32_t service, uint16_t version, uint16_t instance)
{
	assert(npublishes < 128);
	publishes[npublishes].fd = sock;
	publishes[npublishes].service = service;
	publishes[npublishes].version = version;
	publishes[npublishes].instance = instance;
	npublishes++;
	return 0;
}

int qrtr_new_lookup(int sock, uint32_t service, uint16_t version, uint16_t instance)
{
	assert(nlookups < 128);
	lookups[nlookups].fd = sock;
	lookups[nlookups].service = service;
	lookups[nlookups].version = version;
	lookups[nlookups].instance = instance;
	nlookups++;
	return 0;
}

/* Minimal faithful QRTR v1 header decode (32-byte packed header). */
int qrtr_decode(struct qrtr_packet *dest, void *buf, size_t len,
		const struct sockaddr_qrtr *sq)
{
	uint32_t *h = buf;
	(void)sq;

	if (len < 32)
		return -EINVAL;

	dest->version = le32toh(h[0]);
	dest->type    = le32toh(h[1]);
	dest->node    = le32toh(h[2]);
	dest->port    = le32toh(h[3]);
	dest->data     = (char *)buf + 32;
	dest->data_len = len - 32;

	/* ctrl payloads carry service/instance/node/port in the union */
	if ((dest->type == QRTR_TYPE_NEW_SERVER ||
	     dest->type == QRTR_TYPE_DEL_SERVER ||
	     dest->type == QRTR_TYPE_NEW_LOOKUP ||
	     dest->type == QRTR_TYPE_DEL_LOOKUP) && dest->data_len >= 20) {
		uint32_t *p = dest->data;
		dest->service  = le32toh(p[1]);
		dest->instance = le32toh(p[2]);
		dest->node     = le32toh(p[3]);
		dest->port     = le32toh(p[4]);
	} else if (dest->type == QRTR_TYPE_DEL_CLIENT && dest->data_len >= 12) {
		uint32_t *p = dest->data;
		dest->node = le32toh(p[1]);
		dest->port = le32toh(p[2]);
	}
	return 0;
}

/* ------------------------------------------------------------------ *
 * Recording mocks for the watch loop
 * ------------------------------------------------------------------ */
struct watch_reg {
	int fd;
	int (*cb)(int, void *);
	void *data;
	struct watch_flow *flow;
};
static struct watch_reg watch_regs[128];
static int nwatch;

int watch_add_readfd(int fd, int (*cb)(int, void *), void *data,
		     struct watch_flow *flow)
{
	assert(nwatch < 128);
	watch_regs[nwatch].fd = fd;
	watch_regs[nwatch].cb = cb;
	watch_regs[nwatch].data = data;
	watch_regs[nwatch].flow = flow;
	nwatch++;
	return 0;
}

int watch_add_writeq(int fd, struct list_head *queue)
{
	(void)fd; (void)queue;
	return 0;
}

void watch_remove_writeq(int fd)
{
	(void)fd;
}

struct watch_flow *watch_flow_new(void)
{
	static int dummy_flow;
	return (struct watch_flow *)&dummy_flow;
}

/* ------------------------------------------------------------------ *
 * Stubs for the diag core (referenced by peripheral-qrtr.c)
 * ------------------------------------------------------------------ */
struct list_head peripherals = LIST_INIT(peripherals);

int diag_cntl_recv(struct peripheral *perif, const void *buf, size_t len)
{
	(void)perif; (void)buf; (void)len;
	return 0;
}

void dm_broadcast(const void *ptr, size_t len, struct watch_flow *flow)
{
	(void)ptr; (void)len; (void)flow;
}

int hdlc_enqueue(struct list_head *queue, const void *buf, size_t msglen)
{
	(void)queue; (void)buf; (void)msglen;
	return 0;
}

void queue_push(struct list_head *queue, const void *msg, size_t msglen)
{
	(void)queue; (void)msg; (void)msglen;
}

/* ------------------------------------------------------------------ *
 * The unit under test
 * ------------------------------------------------------------------ */
#include "../router/peripheral-qrtr.c"

/* ------------------------------------------------------------------ *
 * Synthetic packet builders
 * ------------------------------------------------------------------ */
static size_t build_hdr(uint8_t *buf, uint32_t type, uint32_t src_node,
			uint32_t src_port, const void *payload, size_t payload_len)
{
	uint32_t *h = (uint32_t *)buf;

	h[0] = htole32(1);            /* version */
	h[1] = htole32(type);
	h[2] = htole32(src_node);
	h[3] = htole32(src_port);
	h[4] = htole32(0);             /* confirm_rx */
	h[5] = htole32(payload_len);  /* size */
	h[6] = htole32(1);             /* dst node (local) */
	h[7] = htole32(0);             /* dst port (CTRL) */
	if (payload_len)
		memcpy(buf + 32, payload, payload_len);
	return 32 + payload_len;
}

static size_t build_del_client(uint8_t *buf, uint32_t node, uint32_t port)
{
	uint32_t payload[5];

	payload[0] = htole32(QRTR_TYPE_DEL_CLIENT); /* ctrl cmd */
	payload[1] = htole32(node);                 /* client.node */
	payload[2] = htole32(port);                 /* client.port */
	payload[3] = 0;
	payload[4] = 0;
	return build_hdr(buf, QRTR_TYPE_DEL_CLIENT, node, port,
			 payload, sizeof(payload));
}

static size_t build_data(uint8_t *buf, const void *payload, size_t len)
{
	return build_hdr(buf, QRTR_TYPE_DATA, 5, 100, payload, len);
}

static void reset_mocks(void)
{
	nwatch = 0;
	npublishes = 0;
	nlookups = 0;
	npairs = 0;
}

static void assert_drained(int fd)
{
	uint8_t b[64];
	ssize_t n = recvfrom(fd, b, sizeof(b), MSG_DONTWAIT, NULL, NULL);
	assert(n < 0 && errno == EAGAIN);
}

/* ------------------------------------------------------------------ *
 * Tests
 * ------------------------------------------------------------------ */
static void test_all_peripherals_publish_and_watch_dci(void)
{
	static const int bases[7] = { 0, 64, 128, 192, 256, 320, 832 };
	int p;

	reset_mocks();
	peripheral_qrtr_init();

	/* 7 peripherals x 4 qrtr_open sockets = 28 fds and 28 read watches */
	assert(npairs == 28);
	assert(nwatch == 28);
	/* per peripheral: 3 publishes (cntl, data, dci) + 1 lookup (cmd) */
	assert(npublishes == 21);
	assert(nlookups == 7);

	for (p = 0; p < 7; p++) {
		int base = bases[p];
		int cntl_fd = pair_fd[p * 4 + 0]; /* qrtr_open order: cntl, data, cmd, dci */
		int data_fd = pair_fd[p * 4 + 1];
		int cmd_fd  = pair_fd[p * 4 + 2];
		int dci_fd  = pair_fd[p * 4 + 3];

		/* watch registration order: cntl, cmd, data, dci */
		assert(watch_regs[p * 4 + 0].fd == cntl_fd);
		assert(watch_regs[p * 4 + 0].cb == qrtr_cntl_recv);
		assert(watch_regs[p * 4 + 1].fd == cmd_fd);
		assert(watch_regs[p * 4 + 1].cb == qrtr_cmd_recv);
		assert(watch_regs[p * 4 + 2].fd == data_fd);
		assert(watch_regs[p * 4 + 2].cb == qrtr_data_recv);
		/* the fix: dci_cmd_fd is watched too, for every peripheral.
		 * (behavioral check: a 4th watch exists for the dci fd; pre-fix
		 * trees register only 3 watches per peripheral and fail the
		 * nwatch == 28 assertion above) */
		assert(watch_regs[p * 4 + 3].fd == dci_fd);
		assert(watch_regs[p * 4 + 3].cb != NULL);

		/* publish order: cntl, data, dci; lookup: cmd */
		assert(publishes[p * 3 + 0].fd == cntl_fd);
		assert(publishes[p * 3 + 0].service == 4097);
		assert(publishes[p * 3 + 0].version == base + 0);
		assert(publishes[p * 3 + 0].instance == 0);
		assert(publishes[p * 3 + 1].fd == data_fd);
		assert(publishes[p * 3 + 1].version == base + 2);
		assert(publishes[p * 3 + 2].fd == dci_fd);
		assert(publishes[p * 3 + 2].version == base + 4);
		assert(lookups[p].fd == cmd_fd);
		assert(lookups[p].service == 4097);
		assert(lookups[p].version == base + 1);
		assert(lookups[p].instance == 0);
	}
	printf("ok: all 7 peripherals publish AND watch dci_cmd_fd; cntl/cmd/data unchanged\n");
}

static void test_dci_queue_drains(void)
{
	uint8_t buf[4096];
	uint8_t payload[16];
	int dci_fd, i, ret;
	int (*cb)(int, void *);
	void *data;

	reset_mocks();
	qrtr_perif_init_subsystem("modem", 0);

	assert(nwatch == 4);
	dci_fd = watch_regs[3].fd;
	cb = watch_regs[3].cb;
	data = watch_regs[3].data;
	assert(cb != NULL);

	/* Flood the dci socket with nameservice notifications (what the kernel
	 * NS delivers on every client close) plus DATA packets. */
	for (i = 0; i < 64; i++) {
		size_t n = build_del_client(buf, 1, 16447 + i);
		assert(send(peer_for(dci_fd), buf, n, 0) == (ssize_t)n);
	}
	memset(payload, 0xab, sizeof(payload));
	for (i = 0; i < 8; i++) {
		size_t n = build_data(buf, payload, sizeof(payload));
		assert(send(peer_for(dci_fd), buf, n, 0) == (ssize_t)n);
	}

	/* the watch callback drains one datagram per invocation */
	for (i = 0; i < 72; i++) {
		ret = cb(dci_fd, data);
		assert(ret == 0);
	}
	assert_drained(dci_fd);
	printf("ok: dci_cmd_fd queue drains (72 synthetic packets, queue empty afterwards)\n");
}

static void test_existing_channels_unchanged(void)
{
	uint8_t buf[4096];
	int fds[3];
	int (*cbs[3])(int, void *);
	void *datas[3];
	int i;

	reset_mocks();
	qrtr_perif_init_subsystem("modem", 0);

	assert(nwatch == 4);
	/* registration order: cntl, cmd, data, dci */
	assert(watch_regs[0].cb == qrtr_cntl_recv);
	assert(watch_regs[1].cb == qrtr_cmd_recv);
	assert(watch_regs[2].cb == qrtr_data_recv);
	for (i = 0; i < 3; i++) {
		fds[i] = watch_regs[i].fd;
		cbs[i] = watch_regs[i].cb;
		datas[i] = watch_regs[i].data;
	}

	/* each existing channel still drains a DEL_CLIENT notification */
	for (i = 0; i < 3; i++) {
		size_t n = build_del_client(buf, 1, 16447);
		assert(send(peer_for(fds[i]), buf, n, 0) == (ssize_t)n);
		assert(cbs[i](fds[i], datas[i]) == 0);
		assert_drained(fds[i]);
	}

	/* publish/lookup calls for the existing channels are unchanged */
	assert(npublishes == 3 && nlookups == 1);
	assert(publishes[0].fd == fds[0] && publishes[0].service == 4097 &&
	       publishes[0].version == 0 && publishes[0].instance == 0); /* cntl base+0 */
	assert(publishes[1].fd == fds[2] && publishes[1].version == 2);   /* data base+2 */
	assert(publishes[2].fd == watch_regs[3].fd && publishes[2].version == 4); /* dci base+4 */
	assert(lookups[0].fd == fds[1] && lookups[0].version == 1);       /* cmd base+1 */
	printf("ok: cntl/cmd/data channels unchanged (registration, publish, lookup, drain)\n");
}

static void test_malformed_packet_returns_error(void)
{
	uint8_t buf[64];
	int dci_fd, ret;

	reset_mocks();
	qrtr_perif_init_subsystem("modem", 0);
	dci_fd = watch_regs[3].fd;

	/* shorter than the 32-byte QRTR v1 header */
	memset(buf, 0xff, 8);
	assert(send(peer_for(dci_fd), buf, 8, 0) == 8);
	ret = watch_regs[3].cb(dci_fd, watch_regs[3].data);
	assert(ret < 0); /* decode failure propagates, like the sibling handlers */
	assert_drained(dci_fd); /* the malformed datagram was still consumed */
	printf("ok: malformed packet returns error and is drained\n");
}

int main(void)
{
	test_all_peripherals_publish_and_watch_dci();
	test_dci_queue_drains();
	test_existing_channels_unchanged();
	test_malformed_packet_returns_error();
	printf("PASS: all dci_cmd_fd drain tests passed\n");
	return 0;
}
