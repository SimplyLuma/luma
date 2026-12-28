// SPDX-License-Identifier: GPL-2.0
/*
 * Goodix GF3626 Fingerprint Sensor Driver (TEE mode)
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * This driver manages the Goodix GF3626 fingerprint sensor in TEE mode.
 * In this configuration, the sensor's SPI bus is owned by the secure
 * world (TrustZone). The kernel driver is responsible only for:
 *
 *   - Power management (regulator enable/disable)
 *   - Hardware reset (GPIO pulse)
 *   - Interrupt forwarding (GPIO IRQ → userspace via poll/read)
 *
 * The sensor is operated through the goodixfp TrustZone application,
 * which communicates with userspace via the TEE subsystem (/dev/tee0).
 *
 * Device tree binding:
 *   compatible = "goodix,gf3626";
 *   vdd-supply = <&pm7250b_l18>;
 *   reset-gpios = <&tlmm 92 GPIO_ACTIVE_LOW>;
 *   interrupt-parent = <&tlmm>;
 *   interrupts = <90 IRQ_TYPE_EDGE_RISING>;
 *   firmware-name = "qcom/sm7125/reatoll/goodixfp.mdt";
 *
 * Userspace interface: see include/uapi/linux/goodix_fp_tee.h
 */

#include <linux/module.h>
#include <linux/kernel.h>
#include <linux/init.h>
#include <linux/miscdevice.h>
#include <linux/fs.h>
#include <linux/poll.h>
#include <linux/interrupt.h>
#include <linux/irq.h>
#include <linux/gpio/consumer.h>
#include <linux/regulator/consumer.h>
#include <linux/of.h>
#include <linux/of_irq.h>
#include <linux/platform_device.h>
#include <linux/delay.h>
#include <linux/uaccess.h>
#include <linux/atomic.h>
#include <linux/wait.h>
#include <linux/pm_wakeup.h>

#include "goodix_fp_tee.h"

#define GF_DRIVER_NAME		"goodix_fp"
#define GF_DEVICE_NAME		"goodix_fp"

/* Reset pulse timing (microseconds) */
#define GF_RESET_HIGH_US	5000	/* 5ms high */
#define GF_RESET_LOW_US		4000	/* 4ms low */

/* Power-on settle time */
#define GF_POWER_SETTLE_US	30000	/* 30ms after regulator enable */

/* Wake event timeout for IRQ */
#define GF_WAKE_TIMEOUT_MS	500

struct gf_dev {
	struct miscdevice	miscdev;
	struct platform_device	*pdev;

	/* Hardware resources */
	struct regulator	*vdd;
	struct gpio_desc	*reset_gpio;
	int			irq;

	/* State */
	atomic_t		irq_count;
	atomic_t		open_count;
	bool			powered;
	bool			irq_enabled;

	/* Wait queue for poll/read */
	wait_queue_head_t	waitq;

	/* Device node access serialization */
	struct mutex		lock;
};

static struct gf_dev *gf_devp;

/* ------------------------------------------------------------------ */
/* Hardware control                                                    */
/* ------------------------------------------------------------------ */

static int gf_power_on(struct gf_dev *gf)
{
	int ret;

	if (gf->powered)
		return 0;

	ret = regulator_enable(gf->vdd);
	if (ret) {
		dev_err(&gf->pdev->dev, "Failed to enable regulator: %d\n", ret);
		return ret;
	}

	/* Settle time after power-on */
	usleep_range(GF_POWER_SETTLE_US, GF_POWER_SETTLE_US + 1000);

	gf->powered = true;
	dev_dbg(&gf->pdev->dev, "Sensor powered on\n");
	return 0;
}

static int gf_power_off(struct gf_dev *gf)
{
	int ret;

	if (!gf->powered)
		return 0;

	ret = regulator_disable(gf->vdd);
	if (ret) {
		dev_err(&gf->pdev->dev, "Failed to disable regulator: %d\n", ret);
		return ret;
	}

	gf->powered = false;
	dev_dbg(&gf->pdev->dev, "Sensor powered off\n");
	return 0;
}

static void gf_hw_reset(struct gf_dev *gf)
{
	/* Active-low reset: drive high (deassert), then low (assert), then high */
	gpiod_set_value_cansleep(gf->reset_gpio, 1);
	usleep_range(GF_RESET_HIGH_US, GF_RESET_HIGH_US + 500);
	gpiod_set_value_cansleep(gf->reset_gpio, 0);
	usleep_range(GF_RESET_LOW_US, GF_RESET_LOW_US + 500);
	gpiod_set_value_cansleep(gf->reset_gpio, 1);
	dev_dbg(&gf->pdev->dev, "Sensor reset pulsed\n");
}

/* ------------------------------------------------------------------ */
/* IRQ handling                                                        */
/* ------------------------------------------------------------------ */

static irqreturn_t gf_irq_handler(int irq, void *dev_id)
{
	struct gf_dev *gf = dev_id;

	atomic_inc(&gf->irq_count);
	wake_up_interruptible(&gf->waitq);
	pm_wakeup_event(&gf->pdev->dev, GF_WAKE_TIMEOUT_MS);

	dev_dbg(&gf->pdev->dev, "IRQ #%d\n", atomic_read(&gf->irq_count));
	return IRQ_HANDLED;
}

static int gf_irq_setup(struct gf_dev *gf)
{
	int ret;

	if (gf->irq_enabled)
		return 0;

	ret = request_threaded_irq(gf->irq, NULL, gf_irq_handler,
				   IRQF_TRIGGER_RISING | IRQF_ONESHOT,
				   GF_DRIVER_NAME, gf);
	if (ret) {
		dev_err(&gf->pdev->dev, "Failed to request IRQ %d: %d\n",
			gf->irq, ret);
		return ret;
	}

	enable_irq_wake(gf->irq);
	gf->irq_enabled = true;
	dev_dbg(&gf->pdev->dev, "IRQ %d enabled\n", gf->irq);
	return 0;
}

static void gf_irq_cleanup(struct gf_dev *gf)
{
	if (!gf->irq_enabled)
		return;

	disable_irq_wake(gf->irq);
	free_irq(gf->irq, gf);
	gf->irq_enabled = false;
	dev_dbg(&gf->pdev->dev, "IRQ %d disabled\n", gf->irq);
}

/* ------------------------------------------------------------------ */
/* File operations                                                     */
/* ------------------------------------------------------------------ */

static int gf_open(struct inode *inode, struct file *filp)
{
	struct gf_dev *gf = gf_devp;
	int ret = 0;

	mutex_lock(&gf->lock);

	if (atomic_inc_return(&gf->open_count) == 1) {
		/* First open: set up IRQ */
		ret = gf_irq_setup(gf);
		if (ret)
			atomic_dec(&gf->open_count);
	}

	filp->private_data = gf;
	mutex_unlock(&gf->lock);
	return ret;
}

static int gf_release(struct inode *inode, struct file *filp)
{
	struct gf_dev *gf = filp->private_data;

	mutex_lock(&gf->lock);

	if (atomic_dec_return(&gf->open_count) == 0) {
		/* Last close: clean up IRQ and power off */
		gf_irq_cleanup(gf);
		gf_power_off(gf);
	}

	mutex_unlock(&gf->lock);
	return 0;
}

static ssize_t gf_read(struct file *filp, char __user *buf,
		       size_t count, loff_t *ppos)
{
	struct gf_dev *gf = filp->private_data;
	__u32 irq_count;
	int ret;

	if (count < sizeof(__u32))
		return -EINVAL;

	if (filp->f_flags & O_NONBLOCK) {
		irq_count = atomic_read(&gf->irq_count);
		if (irq_count == 0)
			return -EAGAIN;
	} else {
		ret = wait_event_interruptible(gf->waitq,
					       atomic_read(&gf->irq_count) > 0);
		if (ret)
			return ret;
		irq_count = atomic_read(&gf->irq_count);
	}

	if (copy_to_user(buf, &irq_count, sizeof(irq_count)))
		return -EFAULT;

	/* Reset count after read */
	atomic_set(&gf->irq_count, 0);
	return sizeof(irq_count);
}

static __poll_t gf_poll(struct file *filp, poll_table *wait)
{
	struct gf_dev *gf = filp->private_data;
	__poll_t mask = 0;

	poll_wait(filp, &gf->waitq, wait);

	if (atomic_read(&gf->irq_count) > 0)
		mask |= EPOLLIN | EPOLLRDNORM;

	return mask;
}

static long gf_ioctl(struct file *filp, unsigned int cmd, unsigned long arg)
{
	struct gf_dev *gf = filp->private_data;
	int ret = 0;
	__u8 val8;
	__u32 val32;

	mutex_lock(&gf->lock);

	switch (cmd) {
	case GF_IOC_INIT:
		/* Legacy: return netlink protocol number */
		val8 = 25;
		if (copy_to_user((void __user *)arg, &val8, sizeof(val8)))
			ret = -EFAULT;
		break;

	case GF_IOC_EXIT:
		/* No-op */
		break;

	case GF_IOC_RESET:
		gf_hw_reset(gf);
		break;

	case GF_IOC_ENABLE_IRQ:
		ret = gf_irq_setup(gf);
		break;

	case GF_IOC_DISABLE_IRQ:
		gf_irq_cleanup(gf);
		break;

	case GF_IOC_ENABLE_SPI_CLK:
		/* No-op in TEE mode — SPI is secure-world only */
		if (copy_from_user(&val32, (void __user *)arg, sizeof(val32)))
			ret = -EFAULT;
		break;

	case GF_IOC_DISABLE_SPI_CLK:
		/* No-op in TEE mode */
		break;

	case GF_IOC_ENABLE_POWER:
		ret = gf_power_on(gf);
		if (!ret)
			gf_hw_reset(gf);
		break;

	case GF_IOC_DISABLE_POWER:
		ret = gf_power_off(gf);
		break;

	case GF_IOC_POWER_RESET:
		gf_power_off(gf);
		usleep_range(10000, 11000);
		ret = gf_power_on(gf);
		if (!ret)
			gf_hw_reset(gf);
		break;

	default:
		ret = -ENOTTY;
		break;
	}

	mutex_unlock(&gf->lock);
	return ret;
}

static const struct file_operations gf_fops = {
	.owner		= THIS_MODULE,
	.open		= gf_open,
	.release	= gf_release,
	.read		= gf_read,
	.poll		= gf_poll,
	.unlocked_ioctl	= gf_ioctl,
	.compat_ioctl	= gf_ioctl,
	.llseek		= no_llseek,
};

/* ------------------------------------------------------------------ */
/* Sysfs                                                               */
/* ------------------------------------------------------------------ */

static ssize_t wake_store(struct device *dev, struct device_attribute *attr,
			  const char *buf, size_t count)
{
	struct gf_dev *gf = dev_get_drvdata(dev);
	bool enable;

	if (kstrtobool(buf, &enable))
		return -EINVAL;

	if (enable)
		enable_irq_wake(gf->irq);
	else
		disable_irq_wake(gf->irq);

	return count;
}
static DEVICE_ATTR_WO(wake);

static ssize_t firmware_name_show(struct device *dev,
				  struct device_attribute *attr, char *buf)
{
	struct gf_dev *gf = dev_get_drvdata(dev);
	const char *fw_name = NULL;

	device_property_read_string(&gf->pdev->dev, "firmware-name", &fw_name);
	return sysfs_emit(buf, "%s\n", fw_name ?: "goodixfp.mdt");
}
static DEVICE_ATTR_RO(firmware_name);

static struct attribute *gf_attrs[] = {
	&dev_attr_wake.attr,
	&dev_attr_firmware_name.attr,
	NULL,
};

static const struct attribute_group gf_attr_group = {
	.attrs = gf_attrs,
};

/* ------------------------------------------------------------------ */
/* Probe / remove                                                      */
/* ------------------------------------------------------------------ */

static int gf_probe(struct platform_device *pdev)
{
	struct gf_dev *gf;
	int ret;

	gf = devm_kzalloc(&pdev->dev, sizeof(*gf), GFP_KERNEL);
	if (!gf)
		return -ENOMEM;

	gf->pdev = pdev;
	platform_set_drvdata(pdev, gf);

	/* Regulator */
	gf->vdd = devm_regulator_get(&pdev->dev, "vdd");
	if (IS_ERR(gf->vdd)) {
		ret = PTR_ERR(gf->vdd);
		dev_err(&pdev->dev, "Failed to get vdd regulator: %d\n", ret);
		return ret;
	}

	/* Reset GPIO (active low) */
	gf->reset_gpio = devm_gpiod_get(&pdev->dev, "reset", GPIOD_OUT_HIGH);
	if (IS_ERR(gf->reset_gpio)) {
		ret = PTR_ERR(gf->reset_gpio);
		dev_err(&pdev->dev, "Failed to get reset GPIO: %d\n", ret);
		return ret;
	}

	/* IRQ */
	gf->irq = platform_get_irq(pdev, 0);
	if (gf->irq < 0) {
		dev_err(&pdev->dev, "Failed to get IRQ: %d\n", gf->irq);
		return gf->irq;
	}

	/* State initialization */
	atomic_set(&gf->irq_count, 0);
	atomic_set(&gf->open_count, 0);
	init_waitqueue_head(&gf->waitq);
	mutex_init(&gf->lock);

	/* Misc device registration */
	gf->miscdev.minor = MISC_DYNAMIC_MINOR;
	gf->miscdev.name = GF_DEVICE_NAME;
	gf->miscdev.fops = &gf_fops;
	gf->miscdev.parent = &pdev->dev;

	ret = misc_register(&gf->miscdev);
	if (ret) {
		dev_err(&pdev->dev, "Failed to register misc device: %d\n", ret);
		return ret;
	}

	/* Sysfs attributes */
	ret = sysfs_create_group(&pdev->dev.kobj, &gf_attr_group);
	if (ret) {
		dev_warn(&pdev->dev, "Failed to create sysfs group: %d\n", ret);
		/* Non-fatal */
	}

	gf_devp = gf;
	dev_info(&pdev->dev, "Goodix GF3626 fingerprint sensor probed (TEE mode)\n");
	return 0;
}

static int gf_remove(struct platform_device *pdev)
{
	struct gf_dev *gf = platform_get_drvdata(pdev);

	sysfs_remove_group(&pdev->dev.kobj, &gf_attr_group);
	misc_deregister(&gf->miscdev);
	gf_irq_cleanup(gf);
	gf_power_off(gf);
	gf_devp = NULL;

	dev_info(&pdev->dev, "Goodix GF3626 fingerprint sensor removed\n");
	return 0;
}

/* ------------------------------------------------------------------ */
/* Device tree matching                                                */
/* ------------------------------------------------------------------ */

static const struct of_device_id gf_of_match[] = {
	{ .compatible = "goodix,gf3626" },
	{ .compatible = "goodix,gf3626-tee" },
	{ /* sentinel */ }
};
MODULE_DEVICE_TABLE(of, gf_of_match);

static struct platform_driver gf_driver = {
	.probe		= gf_probe,
	.remove		= gf_remove,
	.driver		= {
		.name	= GF_DRIVER_NAME,
		.of_match_table = gf_of_match,
	},
};

module_platform_driver(gf_driver);

MODULE_DESCRIPTION("Goodix GF3626 Fingerprint Sensor Driver (TEE mode)");
MODULE_AUTHOR("Luma Phone Project");
MODULE_LICENSE("GPL");
