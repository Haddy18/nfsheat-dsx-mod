#ifndef NFSHEAT_DSX_QUEUE_H
#define NFSHEAT_DSX_QUEUE_H

/* Shared memory between the game plugin and NFSHeatDSXHelper.exe.
 * Packets sent from inside the game process do not drive DSX effects, so the
 * plugin writes them here and the helper sends them to DSX. */

#define DSX_QUEUE_NAME "Local\\NFSHeatDsxQueue"
#define DSXQ_SLOTS 64
#define DSXQ_ENTRY 512

typedef struct {
    volatile LONG head;      /* written by the plugin */
    volatile LONG tail;      /* written by the helper */
    volatile LONG heartbeat; /* plugin alive stamp, GetTickCount */
    volatile LONG connected; /* last ping result, set by the helper */
    volatile LONG haptics;   /* 1 = pad has haptics, 0 = no, -1 = unknown */
    volatile LONG pid;       /* game process id, for exit detection */
    char entries[DSXQ_SLOTS][DSXQ_ENTRY];
} DsxQueue;

#endif
