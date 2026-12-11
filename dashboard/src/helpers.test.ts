import { describe, expect, it } from "vitest";
import { parseSSE } from "./api";
import { chatHref, formatUptime, parseRoute, titleFrom } from "./route";

describe("parseSSE", () => {
  it("returns complete events and keeps the unfinished tail", () => {
    const { events, rest } = parseSSE('data: {"type":"token","content":"Hi"}\n\ndata: {"type":"tok');
    expect(events).toEqual([{ type: "token", content: "Hi" }]);
    expect(rest).toBe('data: {"type":"tok');
  });
  it("handles CRLF, split chunks and junk", () => {
    const a = parseSSE('data: {"type":"start"}\r\n\r\n: comment\n\ndata: not-json\n\ndata: {"type":"done"}\n\n');
    expect(a.events.map((e) => e.type)).toEqual(["start", "done"]);
    expect(a.rest).toBe("");
  });
  it("reassembles an event delivered in pieces", () => {
    let buf = "", all: unknown[] = [];
    for (const piece of ['data: {"type":"to', 'ken","content":"x"}', "\n", "\n"]) {
      buf += piece; const r = parseSSE(buf); buf = r.rest; all = all.concat(r.events);
    }
    expect(all).toEqual([{ type: "token", content: "x" }]);
  });
});

describe("routes", () => {
  it("parses pages and chats", () => {
    expect(parseRoute("")).toEqual({ page: "overview" });
    expect(parseRoute("#/chat")).toEqual({ page: "chat", id: null });
    expect(parseRoute("#/c/abc-123")).toEqual({ page: "chat", id: "abc-123" });
    expect(parseRoute("#/models")).toEqual({ page: "models" });
    expect(parseRoute("#/status")).toEqual({ page: "status" });
    expect(parseRoute("#/nonsense")).toEqual({ page: "overview" });
  });
  it("round-trips ids", () => {
    expect(parseRoute(chatHref("a b/c"))).toEqual({ page: "chat", id: "a b/c" });
    expect(chatHref(null)).toBe("#/chat");
  });
});

describe("formatting", () => {
  it("titles are one line and at most 60 chars", () => {
    expect(titleFrom("  hello \n world ")).toBe("hello world");
    expect(titleFrom("x".repeat(100))).toHaveLength(60);
  });
  it("uptime units", () => {
    expect(formatUptime(30)).toBe("30 s");
    expect(formatUptime(600)).toBe("10.0 min");
    expect(formatUptime(7200)).toBe("2.0 h");
  });
});
