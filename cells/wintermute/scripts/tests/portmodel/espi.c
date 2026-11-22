/*
 * Port model for mainboard_smi_espi_handler(): the mailbox and GPE_CNTL, every access printed in order.
 *   espi <busy polls, -1 = never idle> <index on entry>
 */
#include <stdio.h>
#include <stdlib.h>
#include <types.h>
#include <arch/io.h>
#include <intelblocks/smihandler.h>
#include <soc/iomap.h>
#include <soc/pm.h>
#include "ec.h"

#define REPLY 0xe7

static struct access {
	char op;
	u16 port;
	u8 value;
} trace[400000];
static size_t count;
static u8 idx, reg[256];
static int busy, left;

static void record(char op, u16 port, u8 value)
{
	if (count == sizeof(trace) / sizeof(trace[0])) {
		printf("trace full\n");
		exit(1);
	}
	trace[count++] = (struct access){op, port, value};
}

u8 inb(u16 port)
{
	u8 value = 0;

	if (port == MAILBOX_INDEX) {
		value = idx;
	} else if (port == MAILBOX_DATA) {
		value = reg[idx];
		if (idx == 0) {
			value = (busy < 0 || left > 0) ? reg[0] : 0;
			if (left > 0)
				left--;
		}
	}
	record('r', port, value);
	return value;
}

void outb(u8 value, u16 port)
{
	if (port == MAILBOX_INDEX) {
		idx = value;
	} else if (port == MAILBOX_DATA) {
		reg[idx] = value;
		if (idx == 0) {
			left = busy;
			reg[0x11] = REPLY;
		}
	}
	record('w', port, value);
}

int main(int argc, char **argv)
{
	if (argc != 3)
		return 2;
	busy = atoi(argv[1]);
	idx = strtol(argv[2], NULL, 0);
	mainboard_smi_espi_handler();

	for (size_t i = 0; i < count;) {
		size_t polls = 0;

		while (i + 1 < count && trace[i].op == 'w' && trace[i].port == MAILBOX_INDEX &&
		       trace[i].value == 0 && trace[i + 1].op == 'r' &&
		       trace[i + 1].port == MAILBOX_DATA) {
			polls++;
			i += 2;
		}
		if (polls) {
			printf("polls %zu\n", polls);
			continue;
		}
		printf("%c %#x %#x\n", trace[i].op, trace[i].port, trace[i].value);
		i++;
	}
	printf("index %#x\n", idx);
	return 0;
}
