// SPDX-License-Identifier: GPL-2.0-only
/*
 * Power domain lab for zumapro: switch one unused domain at a time and show
 * what its handshake waits for.  debugfs, in luma-pd/:
 *   status        PMU view of every domain (read only, safe)
 *   dump          write a label, read back its PMU, CMU and Q-channel words
 *   off, on       write a label
 *   prep          bits applied before "off", see PREP_*
 *   ignore_qch    CMU offset of one Q-channel that must not take part
 *   timeout_us    how long "off" waits (vendor: 5000)
 * genpd still counts the domain as on, so nothing else touches it.
 */
#include <linux/arm-smccc.h>
#include <linux/debugfs.h>
#include <linux/delay.h>
#include <linux/io.h>
#include <linux/iopoll.h>
#include <linux/ktime.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/of_address.h>
#include <linux/seq_file.h>
#include <linux/uaccess.h>

#define SMC_PD		0x82000410
#define SMC_REG		0x82000504
#define OPTION		0x800
#define QCH_FIRST	0x3000
#define MAX_REGS	96
#define PREP_PM		BIT(0)	/* option: power management + automatic gating */
#define PREP_QCH	BIT(1)	/* Q-channels: hardware controlled, none ignored */

struct dom {
	char name[16];
	phys_addr_t pmu;
	void __iomem *p, *cmu;
	u32 smc, option, val[MAX_REGS];
	const u16 *regs;
	bool lab, off;
	int last;
	u32 last_us, tries, done;
	ktime_t since;
};
static struct dom doms[32];
static int ndoms;
static struct dom *picked;
static DEFINE_MUTEX(lock);
static struct dentry *root;
static u32 prep, ignore_qch, timeout_us = 5000;

/* Only domains whose hardware no driver of this kernel uses; a read of a
 * register the CMU does not have is an SError, so only listed ones are read
 */
#include "pdlab-regs.h"

static unsigned long smc(unsigned long f, unsigned long a, unsigned long b,
			 unsigned long c)
{
	struct arm_smccc_res r;

	arm_smccc_smc(f, a, b, c, 0, 0, 0, 0, &r);
	return r.a0;
}

static int cfg(struct dom *d, u32 on)
{
	u32 v = (readl(d->p) & ~1) | on;
	unsigned long r = smc(SMC_REG, d->pmu, 1, v);

	if (r)
		pr_err("luma-pd: %s PMU write: %lu\n", d->name, r);
	return r ? -EIO : 0;
}

static void dump(struct dom *d, struct seq_file *s)
{
	u32 i, v;

#define P(fmt, ...) do { if (s) seq_printf(s, fmt "\n", ##__VA_ARGS__); \
	else pr_info("luma-pd: " fmt "\n", ##__VA_ARGS__); } while (0)
	P("%s pmu cfg %08x status %08x +8 %08x +c %08x +10 %08x +14 %08x +18 %08x +1c %08x",
	  d->name, readl(d->p), readl(d->p + 4), readl(d->p + 8), readl(d->p + 0xc),
	  readl(d->p + 0x10), readl(d->p + 0x14), readl(d->p + 0x18), readl(d->p + 0x1c));
	if (!(readl(d->p + 4) & 1)) {
		P("%s is off, CMU not read", d->name);
		return;
	}
	P("%s cmu option %08x", d->name, readl(d->cmu + OPTION));
	for (i = 0; d->regs[i]; i++) {
		v = readl(d->cmu + d->regs[i]);
		if (d->regs[i] < QCH_FIRST)
			P("%s mux +%03x %08x", d->name, d->regs[i], v);
		else
			P("%s qch +%04x %08x%s%s%s", d->name, d->regs[i], v,
			  v & 1 ? " auto" : " MANUAL", v & 2 ? " req" : "",
			  v & 4 ? " ignored" : "");
	}
}

static int do_off(struct dom *d)
{
	ktime_t t0;
	u32 v, i;
	int r;

	if (!d->lab)
		return -EPERM;
	if (!(readl(d->p + 4) & 1))
		return 0;
	pr_info("luma-pd: %s off, prep %u ignore %#x\n", d->name, prep, ignore_qch);
	d->tries++;
	d->option = readl(d->cmu + OPTION);
	for (i = 0; d->regs[i]; i++)
		d->val[i] = readl(d->cmu + d->regs[i]);
	pr_info("luma-pd: %s registers read\n", d->name);
	r = smc(SMC_PD, 0, d->smc, 2);
	if (r)
		pr_warn("luma-pd: %s secure save %d\n", d->name, r);
	v = d->option;
	if (prep & PREP_PM)
		v |= BIT(29) | BIT(28);
	if (prep & PREP_QCH)
		for (i = 0; d->regs[i]; i++)
			if (d->regs[i] >= QCH_FIRST)
				writel((d->val[i] & ~7) | 1, d->cmu + d->regs[i]);
	for (i = 0; d->regs[i]; i++)
		if (d->regs[i] >= QCH_FIRST && d->regs[i] == ignore_qch)
			writel((d->val[i] & ~7) | 6, d->cmu + d->regs[i]);
	writel(v & ~BIT(24), d->cmu + OPTION);
	readl(d->cmu + OPTION);
	t0 = ktime_get();
	r = cfg(d, 0);
	pr_info("luma-pd: %s power-off written (%d)\n", d->name, r);
	if (!r)
		r = readl_poll_timeout(d->p + 4, v, !(v & 1), 5, timeout_us);
	d->last_us = ktime_us_delta(ktime_get(), t0);
	d->last = r;
	if (!r) {
		d->off = true;
		d->done++;
		d->since = ktime_get_boottime();
		pr_info("luma-pd: %s OFF in %u us\n", d->name, d->last_us);
		return 0;
	}
	/* PMU words only: a half-closed CMU can fault */
	pr_err("luma-pd: %s refused (%d): cfg %08x status %08x +8 %08x +c %08x +10 %08x\n",
	       d->name, r, readl(d->p), readl(d->p + 4), readl(d->p + 8),
	       readl(d->p + 0xc), readl(d->p + 0x10));
	cfg(d, 1);
	readl_poll_timeout(d->p + 4, v, v & 1, 5, 5000);
	smc(SMC_PD, 1, d->smc, 2);
	return r;
}

static int do_on(struct dom *d)
{
	u32 v, i;
	int r;

	if (!d->lab)
		return -EPERM;
	if (!d->off)
		return 0;
	r = cfg(d, 1);
	if (!r)
		r = readl_poll_timeout(d->p + 4, v, v & 1, 5, 5000);
	if (r)
		return r;
	r = smc(SMC_PD, 1, d->smc, 2);
	if (r)
		pr_warn("luma-pd: %s secure restore %d\n", d->name, r);
	for (i = 0; d->regs[i]; i++)
		writel(d->val[i], d->cmu + d->regs[i]);
	writel(d->option, d->cmu + OPTION);
	d->off = false;
	pr_info("luma-pd: %s on\n", d->name);
	return 0;
}

static struct dom *find(const char __user *u, size_t n)
{
	char b[16];
	int i;

	if (!n || n >= sizeof(b) || copy_from_user(b, u, n))
		return NULL;
	b[n] = 0;
	for (i = 0; i < ndoms; i++)
		if (!strcmp(strim(b), doms[i].name))
			return &doms[i];
	return NULL;
}

static ssize_t act(const char __user *u, size_t n, int (*fn)(struct dom *))
{
	struct dom *d = find(u, n);
	int r;

	if (!d)
		return -ENOENT;
	mutex_lock(&lock);
	r = fn(d);
	mutex_unlock(&lock);
	return r ? r : n;
}
static ssize_t off_write(struct file *f, const char __user *u, size_t n, loff_t *o)
{ return act(u, n, do_off); }
static ssize_t on_write(struct file *f, const char __user *u, size_t n, loff_t *o)
{ return act(u, n, do_on); }
static const struct file_operations off_fops = { .owner = THIS_MODULE, .write = off_write };
static const struct file_operations on_fops = { .owner = THIS_MODULE, .write = on_write };

static int status_show(struct seq_file *s, void *x)
{
	int i;

	seq_puts(s, "domain       pmu cfg/status  lab last(us) tries done off_s\n");
	for (i = 0; i < ndoms; i++) {
		struct dom *d = &doms[i];
		u32 c = readl(d->p), t = readl(d->p + 4);

		seq_printf(s, "%-12s %-3s %x/%x      %d   %d(%u) %u %u %lld\n", d->name,
			   t & 1 ? "ON" : "off", c, t, d->lab, d->last, d->last_us,
			   d->tries, d->done, d->off && !(t & 1) ?
			   ktime_ms_delta(ktime_get_boottime(), d->since) / 1000 : 0);
	}
	return 0;
}
DEFINE_SHOW_ATTRIBUTE(status);

static int dump_show(struct seq_file *s, void *x)
{
	mutex_lock(&lock);
	if (picked && picked->cmu && picked->lab)
		dump(picked, s);
	mutex_unlock(&lock);
	return 0;
}
static int dump_open(struct inode *i, struct file *f)
{ return single_open(f, dump_show, NULL); }
static ssize_t dump_write(struct file *f, const char __user *u, size_t n, loff_t *o)
{
	struct dom *d = find(u, n);

	if (!d)
		return -ENOENT;
	picked = d;
	return n;
}
static const struct file_operations dump_fops = { .owner = THIS_MODULE,
	.open = dump_open, .read = seq_read, .write = dump_write,
	.llseek = seq_lseek, .release = single_release };

static void unmap(void)
{
	while (ndoms--) {
		if (doms[ndoms].p)
			iounmap(doms[ndoms].p);
		if (doms[ndoms].cmu)
			iounmap(doms[ndoms].cmu);
	}
}

static int __init pdlab_init(void)
{
	struct device_node *np;
	struct resource r;
	const char *l;
	int i;

	for_each_compatible_node(np, NULL, "google,zumapro-pd") {
		struct dom *d = &doms[ndoms];

		if (ndoms == ARRAY_SIZE(doms) || of_address_to_resource(np, 0, &r) ||
		    of_property_read_string(np, "label", &l))
			continue;
		strscpy(d->name, l, sizeof(d->name));
		d->pmu = r.start;
		d->p = ioremap(r.start, 0x20);
		if (!d->p)
			continue;
		of_property_read_u32(np, "samsung,secure-pd-id", &d->smc);
		i = of_property_match_string(np, "reg-names", "cmu");
		if (i >= 0 && !of_address_to_resource(np, i, &r) &&
		    resource_size(&r) >= 0x4000)
			d->cmu = ioremap(r.start, resource_size(&r));
		for (i = 0; i < ARRAY_SIZE(lab_doms); i++)
			if (d->cmu && d->smc && !strcmp(l, lab_doms[i].name)) {
				d->regs = lab_doms[i].regs;
				d->lab = true;
			}
		ndoms++;
	}
	if (!ndoms)
		return -ENODEV;
	root = debugfs_create_dir("luma-pd", NULL);
	debugfs_create_file("status", 0400, root, NULL, &status_fops);
	debugfs_create_file("dump", 0600, root, NULL, &dump_fops);
	debugfs_create_file("off", 0200, root, NULL, &off_fops);
	debugfs_create_file("on", 0200, root, NULL, &on_fops);
	debugfs_create_u32("prep", 0600, root, &prep);
	debugfs_create_u32("ignore_qch", 0600, root, &ignore_qch);
	debugfs_create_u32("timeout_us", 0600, root, &timeout_us);
	pr_info("luma-pd: %d domains\n", ndoms);
	return 0;
}

static void __exit pdlab_exit(void)
{
	int i;

	debugfs_remove_recursive(root);
	for (i = 0; i < ndoms; i++)
		if (doms[i].off && do_on(&doms[i]))
			pr_err("luma-pd: %s stays off\n", doms[i].name);
	unmap();
}
module_init(pdlab_init);
module_exit(pdlab_exit);
MODULE_DESCRIPTION("zumapro power domain lab");
MODULE_LICENSE("GPL");
