/*
 * pulse-jitter: how precisely does a QNX 8.0 container get periodic work done?
 *
 * Part 1, timer pulses. A periodic POSIX timer delivers a pulse (a small,
 * non-blocking QNX kernel message) to a private channel. The main thread runs
 * at a real-time SCHED_FIFO priority, waits for each pulse with
 * MsgReceivePulse() and time-stamps it with ClockCycles(), the free-running
 * CPU cycle counter whose rate the kernel publishes in the system page. The
 * spread of the measured intervals is the jitter a periodic control loop in
 * this container would see.
 *
 * Part 2, message passing. A server thread answers MsgSend() with MsgReply()
 * on a second private channel; the measured round trip is the cost of QNX
 * synchronous message passing, the mechanism every QNX resource manager uses.
 *
 * Only native QNX interfaces are used (channels, pulses, ClockCycles,
 * ClockPeriod, the system page); no files and no network, so it runs in an
 * isolated NONE pod as an unprivileged user.
 *
 * Usage: pulse-jitter [period_us=1000] [samples=2000] [priority=20] [round_trips=10000]
 */
#include <errno.h>
#include <inttypes.h>
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/neutrino.h>
#include <sys/siginfo.h>
#include <sys/syspage.h>

#define PULSE_TICK (_PULSE_CODE_MINAVAIL + 1)

static uint64_t cycles_per_sec;

static double cycles_to_us(uint64_t c)
{
    return (double)c * 1e6 / (double)cycles_per_sec;
}

static int cmp_u64(const void *a, const void *b)
{
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return (x > y) - (x < y);
}

/* Print min, median, 99th percentile, max and mean of n cycle counts, in microseconds. */
static void report(const char *what, uint64_t *v, int n)
{
    uint64_t sum = 0;
    qsort(v, n, sizeof *v, cmp_u64);
    for (int i = 0; i < n; i++) {
        sum += v[i];
    }
    printf("  %-22s min %9.1f  p50 %9.1f  p99 %9.1f  max %9.1f  mean %9.1f  us\n", what,
           cycles_to_us(v[0]), cycles_to_us(v[n / 2]), cycles_to_us(v[(n * 99) / 100]),
           cycles_to_us(v[n - 1]), cycles_to_us(sum / n));
}

static void die(const char *what)
{
    fprintf(stderr, "pulse-jitter: %s: %s\n", what, strerror(errno));
    exit(1);
}

/* Echo server: receive a counter, reply with counter + 1. */
static void *server(void *arg)
{
    int chid = *(int *)arg;
    for (;;) {
        uint32_t msg;
        int rcvid = MsgReceive(chid, &msg, sizeof msg, NULL);
        if (rcvid == -1) {
            break;
        }
        if (rcvid == 0) {
            continue; /* a pulse, nothing to reply to */
        }
        msg++;
        MsgReply(rcvid, EOK, &msg, sizeof msg);
    }
    return NULL;
}

int main(int argc, char **argv)
{
    long period_us = argc > 1 ? atol(argv[1]) : 1000;
    int samples = argc > 2 ? atoi(argv[2]) : 2000;
    int prio = argc > 3 ? atoi(argv[3]) : 20;
    int rounds = argc > 4 ? atoi(argv[4]) : 10000;
    if (period_us < 1 || period_us >= 1000000 || samples < 1 || rounds < 1) {
        fprintf(stderr, "usage: pulse-jitter [period_us 1..999999] [samples] [priority] [round_trips]\n");
        return 2;
    }

    cycles_per_sec = SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    struct _clockperiod tick;
    if (ClockPeriod(CLOCK_REALTIME, NULL, &tick, 0) == -1) {
        die("ClockPeriod");
    }
    struct sched_param sp = {.sched_priority = prio};
    int rc = pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    printf("pulse-jitter: uid %d, SCHED_FIFO priority %d (%s), kernel tick %lu ns, "
           "ClockCycles %" PRIu64 " Hz\n", (int)getuid(), prio, rc == 0 ? "set" : strerror(rc),
           (unsigned long)tick.nsec, cycles_per_sec);

    /* Part 1: a periodic timer that sends a pulse to our own private channel. */
    int chid = ChannelCreate(_NTO_CHF_PRIVATE);
    if (chid == -1) {
        die("ChannelCreate");
    }
    int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
    if (coid == -1) {
        die("ConnectAttach");
    }
    struct sigevent ev;
    SIGEV_PULSE_INIT(&ev, coid, SIGEV_PULSE_PRIO_INHERIT, PULSE_TICK, 0);
    timer_t timer;
    if (timer_create(CLOCK_MONOTONIC, &ev, &timer) == -1) {
        die("timer_create");
    }
    struct itimerspec its = {
        .it_value = {0, period_us * 1000},
        .it_interval = {0, period_us * 1000},
    };
    uint64_t *interval = calloc(samples, sizeof *interval);
    uint64_t *jitter = calloc(samples, sizeof *jitter);
    if (interval == NULL || jitter == NULL) {
        die("calloc");
    }
    if (timer_settime(timer, 0, &its, NULL) == -1) {
        die("timer_settime");
    }
    struct _pulse pulse;
    if (MsgReceivePulse(chid, &pulse, sizeof pulse, NULL) == -1) { /* first tick starts the clock */
        die("MsgReceivePulse");
    }
    uint64_t expected = (uint64_t)period_us * cycles_per_sec / 1000000;
    uint64_t prev = ClockCycles();
    for (int i = 0; i < samples; i++) {
        if (MsgReceivePulse(chid, &pulse, sizeof pulse, NULL) == -1) {
            die("MsgReceivePulse");
        }
        uint64_t now = ClockCycles();
        interval[i] = now - prev;
        jitter[i] = interval[i] > expected ? interval[i] - expected : expected - interval[i];
        prev = now;
    }
    timer_delete(timer);
    printf("timer pulses: %d periods of %ld us received with MsgReceivePulse()\n", samples, period_us);
    report("interval", interval, samples);
    report("|interval - period|", jitter, samples);

    /* Part 2: synchronous message passing round trips to a server thread. */
    int schid = ChannelCreate(_NTO_CHF_PRIVATE);
    if (schid == -1) {
        die("ChannelCreate");
    }
    pthread_t tid;
    if ((rc = pthread_create(&tid, NULL, server, &schid)) != 0) {
        errno = rc;
        die("pthread_create");
    }
    int scoid = ConnectAttach(0, 0, schid, _NTO_SIDE_CHANNEL, 0);
    if (scoid == -1) {
        die("ConnectAttach");
    }
    uint64_t *rtt = calloc(rounds, sizeof *rtt);
    if (rtt == NULL) {
        die("calloc");
    }
    for (uint32_t i = 0; i < (uint32_t)rounds; i++) {
        uint32_t reply;
        uint64_t t0 = ClockCycles();
        if (MsgSend(scoid, &i, sizeof i, &reply, sizeof reply) == -1 || reply != i + 1) {
            die("MsgSend");
        }
        rtt[i] = ClockCycles() - t0;
    }
    printf("message passing: %d MsgSend/MsgReceive/MsgReply round trips between two threads\n", rounds);
    report("round trip", rtt, rounds);
    return 0;
}
