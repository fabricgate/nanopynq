// The simulation ABI, version 1 (docs/spec_sim_abi.md), around the Verilated sim_wrap that `nanopynq build --sim`
// writes: the design's own top with logical pins (lit = 1, pressed = 1). The host pushes the bytes the board
// would receive and pops the bytes it sends; the harness does the UART bit timing. Nothing else is exported.
//
// The build passes: SIM_CLK_HZ (the board's clock), SIM_BIT (clocks per UART bit), SIM_LEDS and SIM_BUTTONS
// (how many of sim_wrap's 32 leds / buttons the top has).
#include <cstdint>
#include "Vsim_wrap.h"
#include "verilated.h"

#ifdef __EMSCRIPTEN__
// The Verilator runtime asks about CPU affinity (verilated.cpp, verilated_threads.cpp); the single-threaded
// wasm has one CPU. Defined here so the .wasm gains no import for them.
#include <cerrno>
#include <pthread.h>
#include <sched.h>
extern "C" {
int pthread_getaffinity_np(pthread_t, size_t, cpu_set_t*) { return ENOSYS; }
int pthread_setaffinity_np(pthread_t, size_t, const cpu_set_t*) { return ENOSYS; }
int sched_getcpu(void) { return 0; }
}
#endif

namespace {
constexpr int BIT = SIM_BIT;
constexpr int LEDS = SIM_LEDS;
constexpr int BUTTONS = SIM_BUTTONS;

VerilatedContext* ctx = nullptr;
Vsim_wrap* top = nullptr;
uint64_t cycles = 0;

struct Ring {
    uint8_t b[4096];
    uint32_t head = 0, tail = 0;
    bool push(uint8_t v) {
        if (head - tail == sizeof b) return false;
        b[head++ % sizeof b] = v;
        return true;
    }
    int pop() { return head == tail ? -1 : b[tail++ % sizeof b]; }
    void clear() { head = tail = 0; }
};
Ring rxq, txq;  // rx: host -> board, tx: board -> host

// host -> uart_rx: one frame (start, 8 data LSB first, stop) = 10 bits of BIT clocks
int rx_byte = -1, rx_bit = 0, rx_clk = 0;
// uart_tx -> host
int tx_state = 0, tx_clk = 0, tx_bit = 0, tx_val = 0;

// sim_pin_duty: per LED, the clocks it was lit in the interval. Only a change of the LEDs costs anything.
uint32_t led_now = 0;         // the LEDs after the last clock
uint64_t lit[32];             // lit clocks in the interval, up to `since`
uint64_t since[32];           // the clock of the LED's last change, or the interval's start if later
uint64_t start[32];           // the clock the interval began at

void drive_rx() {
    if (rx_byte < 0) {
        rx_byte = rxq.pop();
        if (rx_byte < 0) { top->uart_rx = 1; return; }
        rx_bit = 0; rx_clk = 0;
    }
    int level = rx_bit == 0 ? 0 : rx_bit == 9 ? 1 : (rx_byte >> (rx_bit - 1)) & 1;
    top->uart_rx = level;
    if (++rx_clk == BIT) { rx_clk = 0; if (++rx_bit == 10) rx_byte = -1; }
}

void sample_tx() {
    int v = top->uart_tx;
    switch (tx_state) {
    case 0: if (!v) { tx_state = 1; tx_clk = 0; } break;            // start edge
    case 1: if (++tx_clk == BIT / 2) { tx_state = v ? 0 : 2; tx_clk = 0; tx_bit = 0; tx_val = 0; } break;
    case 2:
        if (++tx_clk == BIT) {
            tx_clk = 0;
            if (tx_bit < 8) tx_val |= v << tx_bit++;
            else { if (v) txq.push(uint8_t(tx_val)); tx_state = 3; }  // stop bit must be 1
        }
        break;
    case 3: if (v) tx_state = 0; break;                              // back to idle (still in stop bit)
    }
}

void leds_changed(uint32_t v) {
    for (uint32_t ch = v ^ led_now; ch; ch &= ch - 1) {
        int i = __builtin_ctz(ch);
        if (led_now >> i & 1) lit[i] += cycles - since[i];
        since[i] = cycles;
    }
    led_now = v;
}

void cycle() {
    drive_rx();
    top->clk = 1; top->eval();
    sample_tx();
    top->clk = 0; top->eval();
    ++cycles;
    if (top->leds != led_now) leds_changed(top->leds);
}
}  // namespace

extern "C" {
int sim_abi_version() { return 1; }
double sim_clk_hz() { return double(SIM_CLK_HZ); }
int sim_pin_count(int kind) { return kind == 0 ? LEDS : kind == 1 ? BUTTONS : 0; }

// Power-on: a new model (the top has no reset pin; its registers start from their initial values).
void sim_init() {
    delete top;
    delete ctx;
    ctx = new VerilatedContext;
    top = new Vsim_wrap{ctx};
    rxq.clear(); txq.clear();
    rx_byte = -1; rx_bit = 0; rx_clk = 0;
    tx_state = 0; tx_clk = 0; tx_bit = 0; tx_val = 0;
    cycles = 0;
    top->clk = 0; top->uart_rx = 1; top->buttons = 0;
    top->eval();
    led_now = top->leds;
    for (int i = 0; i < 32; ++i) { lit[i] = 0; since[i] = 0; start[i] = 0; }
}

void sim_tick(uint32_t n) { if (top) while (n--) cycle(); }
int sim_uart_rx_push(int b) { return rxq.push(uint8_t(b)) ? 0 : -1; }
int sim_uart_tx_pop() { return txq.pop(); }
void sim_uart_tx_clear() { txq.clear(); }

void sim_set_pin(int idx, int v) {
    if (top && idx >= 0 && idx < BUTTONS) top->buttons = (top->buttons & ~(1u << idx)) | ((v & 1u) << idx);
}

int sim_get_pin(int idx) { return idx >= 0 && idx < LEDS ? led_now >> idx & 1 : 0; }

double sim_pin_duty(int idx) {
    if (idx < 0 || idx >= LEDS) return 0.0;
    int on = led_now >> idx & 1;
    uint64_t total = cycles - start[idx];
    uint64_t was_lit = lit[idx] + (on ? cycles - since[idx] : 0);
    lit[idx] = 0; since[idx] = cycles; start[idx] = cycles;
    return total ? double(was_lit) / double(total) : double(on);
}

double sim_cycles() { return double(cycles); }
}
