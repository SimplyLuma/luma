// SPDX-License-Identifier: GPL-2.0
/*
 * Pixel 9 (tokay) camera bring-up as a loadable module: camera PMIC
 * read-back, sensor power sequences, sensor IDs and a frame-counter test.
 * Nothing is powered or written at load; debugfs tokay-cam/cmd drives it.
 *
 * Rails, voltages, sequences, delays, addresses, clocks and reset lines are
 * those of the vendor tree for board 0x60a06. Register maps: SLG51002,
 * RT6160 and S2MPG15 from the GPL vendor drivers. Sensor writes are limited
 * to mode_select; EEPROM, OIS and actuator addresses are never opened.
 */
#include <linux/clk.h>
#include <linux/clk-provider.h>
#include <linux/debugfs.h>
#include <linux/delay.h>
#include <linux/firmware/samsung/exynos-acpm-protocol.h>
#include <linux/gpio/consumer.h>
#include <linux/gpio/machine.h>
#include <linux/i2c.h>
#include <linux/io.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/of.h>
#include <linux/pinctrl/consumer.h>
#include <linux/pinctrl/machine.h>
#include <linux/platform_device.h>
#include <linux/uaccess.h>
#include <dt-bindings/clock/google,zuma.h>

/* S2MPG14/15 behind the ACPM: channel 2, one SPEEDY channel per PMIC. */
#define ACPM_CHAN	2
#define PAGE_PMIC	0x01
#define PAGE_GPIO	0x0c
#define SPD_14		0
#define SPD_15		1
#define GPIO_SET_14	0x05
#define GPIO_SET_15	0x08
#define GPIO_OEN	BIT(6)
#define GPIO_OUT	BIT(5)
#define L12S_CTRL	0x3a
#define L12S_EN		BIT(7)
#define L12S_CODE	46	/* 1.85 V: 0.7 V + 46 * 25 mV */

#define SLG_ID		0x1105
#define SLG_MATRIX	0x110d
#define SLG_STATUS	0x1117

#define RT_CNTL		0x01
#define RT_STATUS	0x02
#define RT_DEVID	0x03
#define RT_VSELH	0x05
#define RT_CODE		47	/* 3.2 V: 2.025 V + 47 * 25 mV */

#define CMU_TOP		0x26040000
#define DFTMUX_CIS(n)	(0x3004 + 4 * (n))

#define CCS_FRAME_COUNT	0x0005
#define CCS_MODE_SELECT	0x0100

struct ldo {
	u16 base;
	int min_uv, step_uv, want_uv;
};

static const struct ldo ldos[8] = {	/* want: vendor tree, 0 = unused */
	{ 0x2000, 1200000, 10000, 2900000 }, { 0x2200, 1200000, 10000, 2850000 },
	{ 0x2300, 1200000, 10000, 3000000 }, { 0x2500, 1200000, 10000, 2950000 },
	{ 0x2700, 1200000, 10000, 2900000 }, { 0x2900, 400000, 5000, 1150000 },
	{ 0x3100, 400000, 5000, 1100000 }, { 0x3200, 400000, 5000, 0 },
};

enum rail { END, BB, PP1350, IO, LDO, G14, RESET, MCLK };
struct step { enum rail r; int n; int us; };

struct cam {
	const char *name;
	u32 usi, bus;
	u8 addr, cis;
	u16 id_reg;
	u32 rate;
	struct step up[12];
};

static const struct cam cams[] = {
	{ "selfie",
	  0x108a00c0, 0x108a0000, 0x10, 1, 0x0000, 24000000,
	  { { BB }, { PP1350 }, { IO }, { LDO, 7 }, { LDO, 3 }, { LDO, 5, 1000 },
	    { RESET, 0, 1000 }, { MCLK, 0, 8000 } } },
	{ "main",
	  0x108c00c0, 0x108c0000, 0x3d, 3, 0x0000, 26000000,
	  { { BB }, { PP1350 }, { G14, 2, 1000 }, { G14, 0, 1000 }, { IO, 0, 1000 },
	    { LDO, 1 }, { LDO, 4 }, { RESET, 0, 1000 }, { G14, 1 },
	    { MCLK, 0, 9000 } } },
	/* The vendor tree raises this reset in its resume step, after MCLK. */
	{ "wide",
	  0x108900c0, 0x10890000, 0x1a, 0, 0x0016, 24000000,
	  { { BB }, { PP1350 }, { LDO, 6 }, { LDO, 2 }, { IO, 0, 1000 },
	    { LDO, 4, 8000 }, { MCLK, 0, 1000 }, { RESET, 0, 6000 } } },
};

struct cam_state {
	struct of_changeset ocs;
	bool bus_on;
	struct i2c_client *client;
	struct gpio_desc *reset;
	struct clk *mclk;
	int level;
};

static struct {
	struct platform_device *pdev;
	struct device *dev;
	struct acpm_handle *acpm;
	struct i2c_client *slg, *rt;
	struct pinctrl *pinctrl;
	void __iomem *top;
	struct mutex lock;
	struct dentry *dbg;
	int bb_ref, p1350_ref, io_ref, ldo_ref[8];
	bool cs_on, checked;
	struct cam_state st[ARRAY_SIZE(cams)];
} t;

#define say(fmt, ...) dev_info(t.dev, fmt, ##__VA_ARGS__)

static int pm_rd(u8 page, u8 spd, u8 reg, u8 *v)
{
	return t.acpm->ops->pmic.read_reg(t.acpm, ACPM_CHAN, page, reg, spd, v);
}

static int pm_upd(u8 page, u8 spd, u8 reg, u8 val, u8 mask)
{
	return t.acpm->ops->pmic.update_reg(t.acpm, ACPM_CHAN, page, reg, spd, val, mask);
}

static int pm_gpio(u8 spd, int n, bool on)
{
	u8 reg = (spd ? GPIO_SET_15 : GPIO_SET_14) + n;
	int ret = pm_upd(PAGE_GPIO, spd, reg, on ? GPIO_OUT : 0, GPIO_OUT);

	return ret ?: pm_upd(PAGE_GPIO, spd, reg, GPIO_OEN, GPIO_OEN);
}

static int slg_rd(u16 reg, u8 *v)
{
	u8 a[2] = { reg >> 8, reg };
	struct i2c_msg m[2] = {
		{ .addr = t.slg->addr, .len = 2, .buf = a },
		{ .addr = t.slg->addr, .flags = I2C_M_RD, .len = 1, .buf = v },
	};
	int ret = i2c_transfer(t.slg->adapter, m, 2);

	return ret == 2 ? 0 : ret < 0 ? ret : -EIO;
}

static int slg_wr(u16 reg, u8 v)
{
	u8 b[3] = { reg >> 8, reg, v };
	int ret = i2c_master_send(t.slg, b, 3);

	return ret == 3 ? 0 : ret < 0 ? ret : -EIO;
}

/* Wakes the PMIC from its low-power reset. No output is on after this. */
static int slg_cs(bool on)
{
	int ret;

	if (t.cs_on == on)
		return 0;
	ret = pm_gpio(SPD_15, 0, on);
	if (ret)
		return ret;
	t.cs_on = on;
	t.checked = false;
	usleep_range(10000, 11000);
	return 0;
}

static int slg_ldo_uv(int i)
{
	u8 v;
	int ret = slg_rd(ldos[i].base, &v);

	return ret ?: ldos[i].min_uv + v * ldos[i].step_uv;
}

static int pmic_check(bool program)
{
	u8 id[3] = {}, st = 0, mx = 0, v = 0, lo = 0, hi = 0;
	int i, ret, bad = 0;

	t.checked = false;
	ret = slg_cs(true);
	for (i = 0; !ret && i < 3; i++)
		ret = slg_rd(SLG_ID + i, &id[i]);
	if (!ret)
		ret = slg_rd(SLG_STATUS, &st);
	if (!ret)
		ret = slg_rd(SLG_MATRIX, &mx);
	if (ret) {
		say("pmic: SLG51002 does not answer (%d)\n", ret);
		return ret;
	}
	say("pmic: SLG51002 id %02x%02x%02x status %02x enabled %02x\n",
	    id[2], id[1], id[0], st, mx);
	if (id[0] != 0x03 && id[0] != 0x01) {
		say("pmic: unknown id, stop\n");
		return -ENODEV;
	}

	for (i = 0; i < 8; i++) {
		const struct ldo *l = &ldos[i];
		int uv, code = l->want_uv ? (l->want_uv - l->min_uv) / l->step_uv : -1;

		ret = slg_rd(l->base + 0x60, &lo) ?: slg_rd(l->base + 0x61, &hi);
		if (ret)
			return ret;
		uv = slg_ldo_uv(i);
		if (uv < 0)
			return uv;
		if (program && code >= 0 && uv != l->want_uv) {
			if (mx & BIT(i) || code < lo || code > hi) {
				say("pmic: ldo%d not programmable now\n", i + 1);
				return -EBUSY;
			}
			ret = slg_wr(l->base, code);
			if (ret)
				return ret;
			usleep_range(500, 600);
			uv = slg_ldo_uv(i);
		}
		say("pmic: ldo%d codes %u..%u reads %d uV, vendor %d uV%s\n", i + 1,
		    lo, hi, uv, l->want_uv,
		    !l->want_uv ? " (unused)" : uv == l->want_uv ? " ok" : " DIFFERS");
		if (l->want_uv && uv != l->want_uv)
			bad++;
	}

	ret = pm_rd(PAGE_PMIC, SPD_15, L12S_CTRL, &v);
	if (ret)
		return ret;
	say("pmic: s2mpg15 ldo12 ctrl %02x: %d uV, vendor 1850000 uV%s, %s\n", v,
	    700000 + (v & 0x3f) * 25000, (v & 0x3f) == L12S_CODE ? " ok" : " DIFFERS",
	    v & L12S_EN ? "on" : "off");
	if ((v & 0x3f) != L12S_CODE)
		bad++;
	for (i = 0; i < 3; i++) {
		pm_rd(PAGE_GPIO, SPD_15, GPIO_SET_15 + i, &lo);
		pm_rd(PAGE_GPIO, SPD_14, GPIO_SET_14 + i, &hi);
		say("pmic: gpio%d set s2mpg15 %02x s2mpg14 %02x\n", i, lo, hi);
	}
	t.checked = !bad;
	say("pmic: %d rails differ, power-up %s\n", bad, bad ? "REFUSED" : "allowed");
	return 0;
}

/* The buck-boost only answers while enabled: enable, correct, verify. */
static int bb_on(void)
{
	int ret, id, v;

	ret = pm_gpio(SPD_15, 1, true);
	if (ret)
		return ret;
	usleep_range(2000, 2100);
	id = i2c_smbus_read_byte_data(t.rt, RT_DEVID);
	v = i2c_smbus_read_byte_data(t.rt, RT_VSELH);
	say("bb: id %02x vselh %02x (%d uV) cntl %02x status %02x\n", id, v,
	    v < 0 ? v : 2025000 + (v & 0x7f) * 25000,
	    i2c_smbus_read_byte_data(t.rt, RT_CNTL),
	    i2c_smbus_read_byte_data(t.rt, RT_STATUS));
	if (id < 0 || v < 0 || (id & 0xf0) != 0xa0) {
		pm_gpio(SPD_15, 1, false);
		return -ENODEV;
	}
	if ((v & 0x7f) != RT_CODE) {
		i2c_smbus_write_byte_data(t.rt, RT_VSELH, RT_CODE);
		usleep_range(2000, 2100);
		v = i2c_smbus_read_byte_data(t.rt, RT_VSELH);
		say("bb: vselh now %02x\n", v);
		if (v < 0 || (v & 0x7f) != RT_CODE) {
			pm_gpio(SPD_15, 1, false);
			return -EIO;
		}
	}
	return 0;
}

static int ldo_set(int i, bool on)
{
	const struct ldo *l = &ldos[i];
	u8 mx, st = 0;
	int ret;

	if (on && slg_ldo_uv(i) != l->want_uv) {
		say("ldo%d: selector changed, refused\n", i + 1);
		return -EPERM;
	}
	ret = slg_rd(SLG_MATRIX, &mx) ?:
	      slg_wr(SLG_MATRIX, on ? mx | BIT(i) : mx & ~BIT(i));
	if (ret || !on)
		return ret;
	usleep_range(1000, 1100);
	ret = slg_rd(l->base + 0xc1, &st);
	if (ret)
		return ret;
	if (!(st & BIT(1))) {
		say("ldo%d: output not ok, status %02x\n", i + 1, st);
		return -EIO;
	}
	return 0;
}

static int refd(int *ref, bool on, bool *change)
{
	*change = on ? !(*ref)++ : !--(*ref);
	return 0;
}

static int do_step(int c, const struct step *s, bool on)
{
	struct cam_state *st = &t.st[c];
	bool chg = true;
	char state[8];
	int ret = 0;

	switch (s->r) {
	case BB:
		refd(&t.bb_ref, on, &chg);
		if (chg)
			ret = on ? bb_on() : pm_gpio(SPD_15, 1, false);
		if (ret && on)
			t.bb_ref--;
		if (!on)
			usleep_range(2000, 2100);
		break;
	case PP1350:
		refd(&t.p1350_ref, on, &chg);
		if (chg)
			ret = pm_gpio(SPD_15, 2, on);
		if (ret && on)
			t.p1350_ref--;
		usleep_range(2000, 2100);
		break;
	case IO:
		refd(&t.io_ref, on, &chg);
		if (chg)
			ret = pm_upd(PAGE_PMIC, SPD_15, L12S_CTRL, on ? L12S_EN : 0, L12S_EN);
		if (ret && on)
			t.io_ref--;
		usleep_range(500, 600);
		break;
	case LDO:
		refd(&t.ldo_ref[s->n - 1], on, &chg);
		if (chg)
			ret = ldo_set(s->n - 1, on);
		if (ret && on) {
			t.ldo_ref[s->n - 1]--;
			ldo_set(s->n - 1, false);
		}
		break;
	case G14:
		ret = pm_gpio(SPD_14, s->n, on);
		break;
	case RESET:
		ret = gpiod_direction_output_raw(st->reset, on);
		break;
	case MCLK:
		snprintf(state, sizeof(state), "%s%d", on ? "on" : "off", c);
		if (on) {
			ret = clk_set_rate(st->mclk, cams[c].rate) ?:
			      clk_prepare_enable(st->mclk);
			if (ret)
				break;
			say("%s: mclk %lu Hz, vendor %u\n", cams[c].name,
			    clk_get_rate(st->mclk), cams[c].rate);
			/* CLOCK_REQ of the dummy Q-channel ahead of the pad */
			writel(readl(t.top + DFTMUX_CIS(cams[c].cis)) | BIT(1),
			       t.top + DFTMUX_CIS(cams[c].cis));
			ret = pinctrl_select_state(t.pinctrl,
						   pinctrl_lookup_state(t.pinctrl, state));
			if (ret) {
				writel(readl(t.top + DFTMUX_CIS(cams[c].cis)) & ~BIT(1),
				       t.top + DFTMUX_CIS(cams[c].cis));
				clk_disable_unprepare(st->mclk);
			}
		} else {
			pinctrl_select_state(t.pinctrl, pinctrl_lookup_state(t.pinctrl, state));
			writel(readl(t.top + DFTMUX_CIS(cams[c].cis)) & ~BIT(1),
			       t.top + DFTMUX_CIS(cams[c].cis));
			clk_disable_unprepare(st->mclk);
		}
		break;
	default:
		break;
	}
	if (on && s->us)
		usleep_range(s->us, s->us + 100);
	else if (!on)
		usleep_range(1000, 1100);
	return ret;
}

static void cam_down(int c)
{
	int ret;

	while (t.st[c].level > 0) {
		const struct step *s = &cams[c].up[--t.st[c].level];

		ret = do_step(c, s, false);
		if (ret)
			say("%s: step %d down failed (%d)\n", cams[c].name,
			    t.st[c].level + 1, ret);
	}
	say("%s: down\n", cams[c].name);
}

static const char * const rail_name[] = {
	"", "buck-boost 3.2V", "pp1350", "ldo12s io", "ldo", "s2mpg14 gpio", "reset", "mclk",
};

static int cam_up(int c, int upto)
{
	int ret;

	if (!t.checked) {
		say("power-up refused: run pmic (or set) first\n");
		return -EPERM;
	}
	if (!t.st[c].level) {
		ret = gpiod_direction_output_raw(t.st[c].reset, 0);
		if (ret)
			return ret;
	}
	while (cams[c].up[t.st[c].level].r != END && t.st[c].level < upto) {
		const struct step *s = &cams[c].up[t.st[c].level];

		say("%s: step %d %s %d on\n", cams[c].name, t.st[c].level + 1,
		    rail_name[s->r], s->n);
		ret = do_step(c, s, true);
		if (ret) {
			say("%s: step %d failed (%d), powering down\n", cams[c].name,
			    t.st[c].level + 1, ret);
			cam_down(c);
			return ret;
		}
		t.st[c].level++;
	}
	return 0;
}

static int cam_rd(int c, u16 reg, u8 *buf, int n)
{
	struct i2c_client *cl = t.st[c].client;
	u8 a[2] = { reg >> 8, reg };
	struct i2c_msg m[2] = {
		{ .addr = cl->addr, .len = 2, .buf = a },
		{ .addr = cl->addr, .flags = I2C_M_RD, .len = n, .buf = buf },
	};
	int ret = i2c_transfer(cl->adapter, m, 2);

	return ret == 2 ? 0 : ret < 0 ? ret : -EIO;
}

static int cam_mode(int c, u8 v)
{
	u8 b[3] = { CCS_MODE_SELECT >> 8, CCS_MODE_SELECT & 0xff, v };
	int ret = i2c_master_send(t.st[c].client, b, 3);

	return ret == 3 ? 0 : ret < 0 ? ret : -EIO;
}

static struct device_node *soc_node(u32 usi, const char *kind)
{
	char path[64];

	snprintf(path, sizeof(path), "/soc@0/usi@%x%s", usi, kind);
	return of_find_node_by_path(path);
}

/* The bus nodes are disabled in the running tree: enable USI and I2C. */
static int bus_get(int c)
{
	struct cam_state *st = &t.st[c];
	struct device_node *usi, *bus;
	struct i2c_adapter *adap = NULL;
	char sub[24];
	int ret, i;

	if (st->client)
		return 0;
	snprintf(sub, sizeof(sub), "/i2c@%x", cams[c].bus);
	usi = soc_node(cams[c].usi, "");
	bus = soc_node(cams[c].usi, sub);
	if (!usi || !bus) {
		ret = -ENODEV;
		goto out;
	}
	if (!st->bus_on && !of_device_is_available(usi)) {
		of_changeset_init(&st->ocs);
		ret = of_changeset_update_prop_string(&st->ocs, bus, "status", "okay");
		if (!ret && !of_property_present(usi, "samsung,mode"))
			ret = of_changeset_add_prop_u32(&st->ocs, usi, "samsung,mode", 3);
		if (!ret)
			ret = of_changeset_update_prop_string(&st->ocs, usi, "status", "okay");
		if (!ret)
			ret = of_changeset_apply(&st->ocs);
		if (ret) {
			of_changeset_destroy(&st->ocs);
			goto out;
		}
		st->bus_on = true;
	}
	for (i = 0; i < 20 && !adap; i++) {
		adap = of_find_i2c_adapter_by_node(bus);
		if (!adap)
			msleep(50);
	}
	if (!adap) {
		say("%s: i2c bus did not come up\n", cams[c].name);
		ret = -ENODEV;
		goto out;
	}
	st->client = i2c_new_dummy_device(adap, cams[c].addr);
	put_device(&adap->dev);
	ret = PTR_ERR_OR_ZERO(st->client);
	if (ret)
		st->client = NULL;
	else
		say("%s: bus %d address %02x\n", cams[c].name,
		    st->client->adapter->nr, cams[c].addr);
out:
	of_node_put(usi);
	of_node_put(bus);
	return ret;
}

static int cam_id(int c)
{
	u8 v[4], w[2];
	int i, ok = 0, ret = 0;

	ret = bus_get(c) ?: cam_up(c, 99);
	if (ret)
		return ret;
	usleep_range(10000, 11000);
	for (i = 0; i < 6; i++) {
		ret = cam_rd(c, cams[c].id_reg, v, 2);
		if (!ret)
			ok++;
		say("%s: id %04x = %02x%02x (%d)\n", cams[c].name, cams[c].id_reg,
		    ret ? 0 : v[0], ret ? 0 : v[1], ret);
	}
	if (!cam_rd(c, 0x0000, v, 4) && !cam_rd(c, 0x0016, w, 2))
		say("%s: 0000: %4ph  0016: %2ph\n", cams[c].name, v, w);
	say("%s: %d of 6 id reads answered\n", cams[c].name, ok);
	cam_down(c);
	return ok == 6 ? 0 : -EIO;
}

static int cam_dump(int c)
{
	static const u16 r[][2] = {
		{ 0x0000, 0x30 }, { 0x0100, 0x20 }, { 0x0200, 0x10 }, { 0x0300, 0x20 },
		{ 0x0340, 0x20 }, { 0x0380, 0x10 }, { 0x0400, 0x10 }, { 0x0800, 0x30 },
		{ 0x1000, 0x40 }, { 0x1100, 0xd0 },
	};
	int i, j, ret;
	u8 v[16];

	ret = bus_get(c) ?: cam_up(c, 99);
	if (ret)
		return ret;
	usleep_range(10000, 11000);
	for (i = 0; i < ARRAY_SIZE(r); i++)
		for (j = 0; j < r[i][1]; j += 16) {
			ret = cam_rd(c, r[i][0] + j, v, 16);
			say("%s: ccs %04x: %*ph (%d)\n", cams[c].name, r[i][0] + j,
			    ret ? 0 : 16, v, ret);
		}
	cam_down(c);
	return 0;
}

static int cam_stream(int c, int ms)
{
	int ret, i, total = 0;
	u8 fc = 0, prev = 0, mode = 0;

	ret = bus_get(c) ?: cam_up(c, 99);
	if (ret)
		return ret;
	usleep_range(10000, 11000);
	ret = cam_mode(c, 1);
	say("%s: stream on (%d)\n", cams[c].name, ret);
	for (i = 0; !ret && i <= ms; i += 100) {
		ret = cam_rd(c, CCS_FRAME_COUNT, &fc, 1) ?:
		      cam_rd(c, CCS_MODE_SELECT, &mode, 1);
		if (i > 100)
			total += (u8)(fc - prev);
		prev = fc;
		if (i < 1000 || !(i % 1000))
			say("%s: t%d mode %u frame_count %u total %d (%d)\n",
			    cams[c].name, i, mode, fc, total, ret);
		msleep(100);
	}
	cam_mode(c, 0);
	msleep(100);
	cam_down(c);
	return ret;
}

static void all_off(void)
{
	int i;
	u8 mx = 0;

	for (i = 0; i < ARRAY_SIZE(cams); i++)
		if (t.st[i].level)
			cam_down(i);
	if (t.cs_on) {
		slg_rd(SLG_MATRIX, &mx);
		say("off: slg51002 enabled %02x\n", mx);
	}
	slg_cs(false);
}

static ssize_t cmd_write(struct file *f, const char __user *ub, size_t len, loff_t *pos)
{
	char b[48] = {}, w[3][16] = {};
	int c, n = 99, ret = -EINVAL;

	if (len >= sizeof(b) || copy_from_user(b, ub, len))
		return -EINVAL;
	if (sscanf(b, "%15s %15s %15s", w[0], w[1], w[2]) < 1)
		return -EINVAL;
	if (w[2][0] && kstrtoint(w[2], 0, &n))
		return -EINVAL;
	for (c = 0; c < ARRAY_SIZE(cams); c++)
		if (!strcmp(w[1], cams[c].name))
			break;

	mutex_lock(&t.lock);
	if (!strcmp(w[0], "pmic")) {
		ret = pmic_check(false);
	} else if (!strcmp(w[0], "set")) {
		ret = pmic_check(true);
	} else if (!strcmp(w[0], "off")) {
		all_off();
		ret = 0;
	} else if (c < ARRAY_SIZE(cams)) {
		if (!strcmp(w[0], "up"))
			ret = cam_up(c, n);
		else if (!strcmp(w[0], "down"))
			cam_down(c), ret = 0;
		else if (!strcmp(w[0], "id"))
			ret = cam_id(c);
		else if (!strcmp(w[0], "dump"))
			ret = cam_dump(c);
		else if (!strcmp(w[0], "stream") && !c)
			ret = cam_stream(c, clamp(n, 1000, 60000));
	}
	mutex_unlock(&t.lock);
	say("cmd %s %s: %d\n", w[0], w[1], ret);
	return ret ? ret : len;
}

static const struct file_operations cmd_fops = {
	.owner = THIS_MODULE,
	.open = simple_open,
	.write = cmd_write,
};

static struct gpiod_lookup_table resets = {
	.dev_id = "tokay-cam",
	.table = {
		GPIO_LOOKUP("gpp6", 2, "selfie", GPIO_ACTIVE_HIGH),
		GPIO_LOOKUP("gpp10", 2, "main", GPIO_ACTIVE_HIGH),
		GPIO_LOOKUP("gpp4", 2, "wide", GPIO_ACTIVE_HIGH),
		{ }
	},
};

#define MAP(st, pin, fn) PIN_MAP_MUX_GROUP("tokay-cam", st, "10840000.pinctrl", pin, fn)
static const struct pinctrl_map maps[] = {
	MAP("on0", "gpp5-0", "sensor-mclk2-fn-pins"), MAP("off0", "gpp5-0", "sensor-mclk2-out-pins"),
	MAP("on1", "gpp9-0", "sensor-mclk4-fn-pins"), MAP("off1", "gpp9-0", "sensor-mclk4-out-pins"),
	MAP("on2", "gpp3-0", "sensor-mclk1-fn-pins"), MAP("off2", "gpp3-0", "sensor-mclk1-out-pins"),
};

static int tokay_cam_probe(struct platform_device *pdev)
{
	static const int clk_id[] = { CLK_DOUT_CMU_CIS_CLK1, CLK_DOUT_CMU_CIS_CLK3,
				      CLK_DOUT_CMU_CIS_CLK0 };
	struct device *dev = &pdev->dev;
	struct of_phandle_args args = { .args_count = 1 };
	struct device_node *np;
	struct i2c_adapter *adap;
	int i;

	t.dev = dev;
	np = of_find_node_by_path("/firmware/power-management");
	if (!np)
		return dev_err_probe(dev, -ENODEV, "acpm node\n");
	t.acpm = devm_acpm_get_by_node(dev, np);
	of_node_put(np);
	if (IS_ERR(t.acpm))
		return dev_err_probe(dev, PTR_ERR(t.acpm), "acpm\n");
	t.pinctrl = devm_pinctrl_get(dev);
	if (IS_ERR(t.pinctrl))
		return dev_err_probe(dev, PTR_ERR(t.pinctrl), "pinctrl\n");
	for (i = 0; i < ARRAY_SIZE(maps); i++)
		if (IS_ERR(pinctrl_lookup_state(t.pinctrl, maps[i].name)))
			return dev_err_probe(dev, -ENODEV, "pin state %s\n", maps[i].name);
	t.top = devm_ioremap(dev, CMU_TOP, 0x4000);
	if (!t.top)
		return -ENOMEM;

	args.np = of_find_node_by_path("/soc@0/clock-controller@26040000");
	for (i = 0; i < ARRAY_SIZE(cams); i++) {
		t.st[i].reset = devm_gpiod_get(dev, cams[i].name, GPIOD_ASIS);
		if (IS_ERR(t.st[i].reset))
			return dev_err_probe(dev, PTR_ERR(t.st[i].reset), "%s reset\n",
					     cams[i].name);
		args.args[0] = clk_id[i];
		t.st[i].mclk = of_clk_get_from_provider(&args);
		if (IS_ERR(t.st[i].mclk))
			return dev_err_probe(dev, PTR_ERR(t.st[i].mclk), "%s mclk\n",
					     cams[i].name);
	}
	of_node_put(args.np);

	np = soc_node(0x108b00c0, "/i2c@108b0000");
	adap = of_find_i2c_adapter_by_node(np);
	of_node_put(np);
	if (!adap)
		return dev_err_probe(dev, -ENODEV, "hsi2c_4\n");
	t.slg = devm_i2c_new_dummy_device(dev, adap, 0x75);
	t.rt = devm_i2c_new_dummy_device(dev, adap, 0x77);
	put_device(&adap->dev);
	if (IS_ERR(t.slg) || IS_ERR(t.rt))
		return dev_err_probe(dev, -EBUSY, "pmic addresses\n");

	t.dbg = debugfs_create_dir("tokay-cam", NULL);
	debugfs_create_file("cmd", 0200, t.dbg, NULL, &cmd_fops);
	say("ready, nothing powered\n");
	return 0;
}

static struct platform_driver tokay_cam_driver = {
	.driver = { .name = "tokay-cam", .suppress_bind_attrs = true },
	.probe = tokay_cam_probe,
};

static int __init tokay_cam_init(void)
{
	int ret;

	if (!of_machine_is_compatible("google,tokay"))
		return -ENODEV;
	mutex_init(&t.lock);
	gpiod_add_lookup_table(&resets);
	ret = pinctrl_register_mappings(maps, ARRAY_SIZE(maps));
	if (ret)
		goto gpio;
	ret = platform_driver_register(&tokay_cam_driver);
	if (ret)
		goto map;
	t.pdev = platform_device_register_simple("tokay-cam", PLATFORM_DEVID_NONE, NULL, 0);
	ret = PTR_ERR_OR_ZERO(t.pdev);
	if (!ret && !t.dbg)
		ret = -ENODEV;
	if (!ret)
		return 0;
	if (!IS_ERR(t.pdev))
		platform_device_unregister(t.pdev);
	platform_driver_unregister(&tokay_cam_driver);
map:
	pinctrl_unregister_mappings(maps);
gpio:
	gpiod_remove_lookup_table(&resets);
	return ret;
}

static void __exit tokay_cam_exit(void)
{
	int i;

	debugfs_remove_recursive(t.dbg);
	mutex_lock(&t.lock);
	all_off();
	mutex_unlock(&t.lock);
	for (i = 0; i < ARRAY_SIZE(cams); i++) {
		if (t.st[i].client)
			i2c_unregister_device(t.st[i].client);
		if (t.st[i].bus_on) {
			of_changeset_revert(&t.st[i].ocs);
			of_changeset_destroy(&t.st[i].ocs);
		}
		clk_put(t.st[i].mclk);
	}
	platform_device_unregister(t.pdev);
	platform_driver_unregister(&tokay_cam_driver);
	pinctrl_unregister_mappings(maps);
	gpiod_remove_lookup_table(&resets);
}

module_init(tokay_cam_init);
module_exit(tokay_cam_exit);
MODULE_DESCRIPTION("Pixel 9 camera bring-up");
MODULE_LICENSE("GPL");
