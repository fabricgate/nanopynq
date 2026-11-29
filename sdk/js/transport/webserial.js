// A Web Serial port (navigator.serial) as transport/uartbone.js needs it: write(Uint8Array),
// readExactly(n, timeoutMs) -> Uint8Array and resetInput(). readAtMost(n, timeoutMs) is pyserial's read, which
// nanopynq's Python needs in the browser (src/nanopynq/browser.py, examples/pyodide). The browser end of
// src/nanopynq/transport/serialport.py.
// A classic script that defines one global, `SerialLink`, and is also a CommonJS module for Node.
"use strict";

const QUIET_MS = 100, DRAIN_MAX_MS = 1000; // a Tang Nano 20K delivered 2632 kept bytes within 16 ms of open
const MAX_BUF_BYTES = 1024 * 1024; // cap queued RX bytes so a noisy board cannot exhaust memory

// Web Serial has no read timeout or input flush, so a pump fills a bounded chunk queue and readers wait on it.
class SerialLink {
  // onReadError(error): reading failed while open (unplugged, ...); the pump stops, so later reads time out.
  constructor(port, onReadError = () => {}, maxBufBytes = MAX_BUF_BYTES) {
    this.port = port;
    this._chunks = [];
    this._headOffset = 0;
    this._buffered = 0;
    this._seen = 0;
    this._maxBufBytes = maxBufBytes;
    this.waiter = null;
    this.closed = false;
    this.breaking = false;
    this.onReadError = onReadError;
  }
  get buf() {
    const out = new Uint8Array(this._buffered);
    let pos = 0;
    for (let i = 0; i < this._chunks.length; i++) {
      const c = i === 0 && this._headOffset ? this._chunks[i].subarray(this._headOffset) : this._chunks[i];
      out.set(c, pos);
      pos += c.length;
    }
    return out;
  }
  _push(chunk) {
    if (!chunk || !chunk.length) return;
    this._seen += chunk.length;
    if (chunk.length >= this._maxBufBytes) {
      this._chunks = [chunk.subarray(chunk.length - this._maxBufBytes)];
      this._headOffset = 0;
      this._buffered = this._maxBufBytes;
      return;
    }
    this._chunks.push(chunk);
    this._buffered += chunk.length;
    if (this._buffered > this._maxBufBytes) this._drop(this._buffered - this._maxBufBytes);
  }
  _drop(n) {
    let left = Math.min(n, this._buffered);
    this._buffered -= left;
    while (left > 0 && this._chunks.length) {
      const avail = this._chunks[0].length - this._headOffset;
      if (left < avail) { this._headOffset += left; return; }
      left -= avail;
      this._chunks.shift();
      this._headOffset = 0;
    }
  }
  _take(n) {
    const take = Math.min(n, this._buffered);
    const out = new Uint8Array(take);
    let pos = 0;
    while (pos < take) {
      const head = this._chunks[0];
      const avail = head.length - this._headOffset;
      const copy = Math.min(avail, take - pos);
      out.set(head.subarray(this._headOffset, this._headOffset + copy), pos);
      pos += copy;
      this._headOffset += copy;
      if (this._headOffset === head.length) {
        this._chunks.shift();
        this._headOffset = 0;
      }
    }
    this._buffered -= take;
    return out;
  }
  async open(options) {
    let opened = false;
    try {
      await this.port.open(options);
      opened = true;
      this.writer = this.port.writable.getWriter();
      this.reader = this.port.readable.getReader();
      this.pump = this._pump();
      // What the board sent while the port was closed (the boot text of the design in the flash) is kept by the
      // debugger and arrives right after open; resetInput() cannot reach it. Drop input until QUIET_MS pass without
      // any, for at most DRAIN_MAX_MS (a design that never stops sending).
      for (let seen = -1, end = performance.now() + DRAIN_MAX_MS; seen !== this._seen && performance.now() < end;) {
        seen = this._seen;
        await new Promise((resolve) => setTimeout(resolve, QUIET_MS));
      }
      this.resetInput();
    } catch (e) {
      this.closed = true;
      if (this.reader) {
        try { await this.reader.cancel(); } catch {}
        if (this.pump) try { await this.pump; } catch {}
        try { this.reader.releaseLock(); } catch {}
      }
      if (this.writer) try { this.writer.releaseLock(); } catch {}
      if (opened) try { await this.port.close(); } catch {}
      throw e;
    }
  }
  async _pump() {
    try {
      for (;;) {
        const { value, done } = await this.reader.read();
        if (done) break;
        this._push(value);
        if (this.waiter) this.waiter();
      }
    } catch (e) {
      if (!this.closed) this.onReadError(e);
    }
  }
  resetInput() { this._chunks.length = 0; this._headOffset = 0; this._buffered = 0; }
  // Holds a break on the line for ms (pyserial's send_break).
  async sendBreak(ms) {
    await this.port.setSignals({ break: true });
    if (this.closed) {
      try { await this.port.setSignals({ break: false }); } catch {}
      return;
    }
    this.breaking = true;
    await new Promise((resolve) => setTimeout(resolve, ms));
    if (this.breaking) {
      this.breaking = false;
      await this.port.setSignals({ break: false });
    }
  }
  write(bytes) {
    if (this.closed) return Promise.reject(new Error("port closed"));
    return this.writer.write(bytes);
  }
  async readExactly(n, timeoutMs) {
    await this._fill(n, timeoutMs);
    if (this._buffered < n) throw new Error(`timeout: expected ${n} bytes, got ${this._buffered}`);
    return this._take(n);
  }
  // pyserial's read(n): what came within the time, at most n bytes (fewer, or none, at the timeout).
  // A closed link throws "port closed", as pyserial raises on a closed port.
  async readAtMost(n, timeoutMs) {
    if (this.closed) throw new Error("port closed");
    await this._fill(n, timeoutMs);
    return this._take(n);
  }
  // Waits until n bytes are in or the time is up; throws "port closed" when the link closes first.
  async _fill(n, timeoutMs) {
    const deadline = performance.now() + timeoutMs;
    while (this._buffered < n) {
      if (this.closed) throw new Error("port closed");
      const left = deadline - performance.now();
      if (left <= 0) return;
      await new Promise((resolve) => {
        const timer = setTimeout(resolve, left);
        this.waiter = () => { clearTimeout(timer); resolve(); };
      });
      this.waiter = null;
    }
  }
  async close() {
    this.closed = true;
    if (this.waiter) this.waiter(); // a waiting read fails now, not at its timeout
    if (this.breaking) {
      this.breaking = false;
      try { await this.port.setSignals({ break: false }); } catch {} // not left on
    }
    if (this.reader) try { await this.reader.cancel(); } catch {}
    if (this.pump) await this.pump;
    if (this.reader) try { this.reader.releaseLock(); } catch {}
    if (this.writer) try { this.writer.releaseLock(); } catch {}
    try { await this.port.close(); } catch {}
  }
}

if (typeof module !== "undefined") module.exports = { SerialLink };
