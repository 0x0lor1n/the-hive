/*
 * Port model for ec_enable_dock_usb(), which the harness cuts out of ramstage.c into dock-fn.inc.
 *   dock <value of the property> <EC status> <1 = a set takes effect, 0 = the EC ignores it>
 */
#include <stdio.h>
#include <stdlib.h>
#include <types.h>
#include <arch/io.h>
#include <cf9_reset.h>
#include <console/console.h>
#include "ec.h"
#include "dock-fn.inc"

static u8 idx, reg[256], value;
static int status, sticks, cmds, sets;

static void run_cmd(void)
{
	const u16 pid = reg[0x13] | reg[0x14] << 8;

	cmds++;
	reg[0x11] = status;
	if (status || reg[0] != CMD_PROPERTY || pid != PID_DOCK_USB)
		return;
	if (reg[0x12] == PROPERTY_GET) {
		reg[PROPERTY_DATA] = value;
		return;
	}
	sets++;
	if (sticks)
		value = reg[PROPERTY_DATA];
}

u8 inb(u16 port)
{
	if (port == MAILBOX_INDEX)
		return idx;
	if (port == MAILBOX_DATA)
		return idx == 0 ? 0 : reg[idx];
	return 0;
}

void outb(u8 v, u16 port)
{
	if (port == MAILBOX_INDEX) {
		idx = v;
	} else if (port == MAILBOX_DATA) {
		reg[idx] = v;
		if (idx == 0)
			run_cmd();
	}
}

static void summary(int reset)
{
	printf("reset %d cmds %d sets %d value %u\n", reset, cmds, sets, value);
}

void full_reset(void)
{
	summary(1);
	exit(0);
}

int main(int argc, char **argv)
{
	if (argc != 4)
		return 2;
	value = atoi(argv[1]);
	status = atoi(argv[2]);
	sticks = atoi(argv[3]);
	ec_enable_dock_usb();
	summary(0);
	return 0;
}
