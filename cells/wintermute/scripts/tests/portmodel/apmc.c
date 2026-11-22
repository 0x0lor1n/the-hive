/*
 * Port model for mainboard_smi_apmc(): the mailbox, APM_STS, an EC holding the Peak Shift properties.
 *   apmc <EC status, -1 = never idle> <APMC value> <request byte>..
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <types.h>
#include <arch/io.h>
#include <cpu/x86/smm.h>
#include "ec.h"

#define INDEX 0x2a
#define PID_ENABLE 0x4ea
#define PID_SUNDAY 0x4ee
#define DAYS 7
#define STATUS_NO_PID 0x02

static u8 idx, reg[256], sts, enable, slot[DAYS][4];
static int ec_status, cmds, sets, stray;

static void run_cmd(void)
{
	const u8 op = reg[0x12], len = reg[0x17];
	const u16 pid = reg[0x13] | reg[0x14] << 8;
	u8 *field = NULL;

	cmds++;
	if (ec_status < 0)
		return;
	reg[0x11] = ec_status;
	if (ec_status)
		return;
	if (pid == PID_ENABLE)
		field = &enable;
	else if (pid >= PID_SUNDAY && pid < PID_SUNDAY + DAYS)
		field = slot[pid - PID_SUNDAY];
	if (reg[0] != CMD_PROPERTY || !field) {
		reg[0x11] = STATUS_NO_PID;
		return;
	}
	if (op == PROPERTY_GET) {
		memcpy(&reg[PROPERTY_DATA], field, field == &enable ? 1 : 4);
		return;
	}
	sets++;
	memcpy(field, &reg[PROPERTY_DATA], field == &enable ? 1 : 4);
	printf("set %#x len %u:", pid, len);
	for (int i = 0; i < len; i++)
		printf(" %02x", reg[PROPERTY_DATA + i]);
	printf("\n");
}

u8 inb(u16 port)
{
	if (port == MAILBOX_INDEX)
		return idx;
	if (port == APM_STS)
		return sts;
	if (port == MAILBOX_DATA)
		return idx == 0 ? ec_status < 0 : reg[idx];
	stray++;
	return 0;
}

void outb(u8 value, u16 port)
{
	if (port == MAILBOX_INDEX) {
		idx = value;
	} else if (port == APM_STS) {
		sts = value;
	} else if (port == MAILBOX_DATA) {
		reg[idx] = value;
		if (idx == 0)
			run_cmd();
	} else {
		stray++;
	}
}

int main(int argc, char **argv)
{
	if (argc < 3)
		return 2;
	ec_status = atoi(argv[1]);
	const u8 apmc = strtol(argv[2], NULL, 0);
	for (int d = 0; d < DAYS; d++)
		memcpy(slot[d], (u8[]){0x18 + d, 0x44, 0x3c, 0xa0 + d}, 4);

	for (int i = 3; i < argc; i++) {
		const u8 request = strtol(argv[i], NULL, 0);

		idx = INDEX;
		sts = request;
		cmds = sets = 0;
		const int handled = mainboard_smi_apmc(apmc);
		printf("request %#x result %#x handled %d cmds %d sets %d enable %u index %#x\n",
		       request, sts, handled, cmds, sets, enable, idx);
	}
	for (int d = 0; d < DAYS; d++)
		printf("slot %d: %02x %02x %02x %02x\n", d, slot[d][0], slot[d][1], slot[d][2],
		       slot[d][3]);
	printf("stray %d\n", stray);
	return 0;
}
