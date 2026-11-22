#include <stdio.h>

#define BIOS_ERR 3
#define BIOS_INFO 6
#define printk(level, ...) printf("printk: " __VA_ARGS__)
