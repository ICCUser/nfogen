import { describe, expect, it } from "vitest";
import { formatBytes, formatEta, formatTransfer } from "./transfer";

const MB = 1024 * 1024;
const GB = 1024 * MB;

describe("formatBytes", () => {
  it("uses 1024-based French units", () => {
    expect(formatBytes(512)).toBe("512 o");
    expect(formatBytes(1536)).toBe("1,5 Ko");
    expect(formatBytes(85 * MB)).toBe("85,0 Mo");
    expect(formatBytes(1.2 * GB)).toBe("1,2 Go");
  });
});

describe("formatEta", () => {
  it("rounds to seconds, minutes, then hours", () => {
    expect(formatEta(19.2)).toBe("reste ~20 s");
    expect(formatEta(185)).toBe("reste ~3 min");
    expect(formatEta(3900)).toBe("reste ~1 h 05");
    expect(formatEta(-3)).toBe("reste ~0 s");
  });
});

describe("formatTransfer", () => {
  it("shows sizes, rate and remaining time", () => {
    expect(
      formatTransfer({ bytes_done: 1.2 * GB, bytes_total: 2.8 * GB, rate_bps: 85 * MB, eta_seconds: 19.3 }),
    ).toBe("1,2 Go / 2,8 Go · 85,0 Mo/s · reste ~20 s");
  });
  it("omits rate and remaining time when unknown", () => {
    expect(formatTransfer({ bytes_done: 2 * GB, bytes_total: 2 * GB, rate_bps: null, eta_seconds: null })).toBe(
      "2,0 Go / 2,0 Go",
    );
  });
});
