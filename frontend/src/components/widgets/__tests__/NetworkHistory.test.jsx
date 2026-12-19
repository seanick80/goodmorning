import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, act } from "@testing-library/react";
import NetworkHistory, { AUTO_CLOSE_MS } from "../NetworkHistory";

vi.mock("@tanstack/react-query", () => ({
  useQuery: vi.fn(),
}));

import { useQuery } from "@tanstack/react-query";

const DATA = {
  hours: 24,
  bucket_minutes: 5,
  start: "2026-12-19T09:00:00Z",
  series: [
    { target: "router", label: "Orbi router", kind: "lan", rtt_ms: [80, null, 90], loss_pct: [0, null, 10] },
    { target: "netflix", label: "Netflix", kind: "internet", rtt_ms: [30, 31, 29], loss_pct: [0, 0, 0] },
  ],
  router_cpu: [100, null, 100],
};

describe("NetworkHistory", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    useQuery.mockReturnValue({ data: DATA, isLoading: false, isError: false });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("draws home, streaming and router CPU charts with legends", () => {
    render(<NetworkHistory onClose={() => {}} />);
    expect(screen.getByLabelText("Home network")).toBeInTheDocument();
    expect(screen.getByLabelText("Streaming")).toBeInTheDocument();
    expect(screen.getByLabelText("Router CPU")).toBeInTheDocument();
    expect(screen.getByText("Orbi router")).toBeInTheDocument();
    expect(screen.getByText("Netflix")).toBeInTheDocument();
    expect(screen.getAllByText("Packet loss")).toHaveLength(1);
  });

  it("closes on the X", () => {
    const onClose = vi.fn();
    render(<NetworkHistory onClose={onClose} />);
    fireEvent.click(screen.getByLabelText("Close network history"));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("closes on Escape", () => {
    const onClose = vi.fn();
    render(<NetworkHistory onClose={onClose} />);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("closes itself after 20 seconds", () => {
    const onClose = vi.fn();
    render(<NetworkHistory onClose={onClose} />);
    act(() => vi.advanceTimersByTime(AUTO_CLOSE_MS - 1));
    expect(onClose).not.toHaveBeenCalled();
    act(() => vi.advanceTimersByTime(1));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("switches to 7 days and restarts the timer", () => {
    const onClose = vi.fn();
    render(<NetworkHistory onClose={onClose} />);
    act(() => vi.advanceTimersByTime(15_000));
    fireEvent.click(screen.getByText("7 days"));
    expect(useQuery).toHaveBeenLastCalledWith(expect.objectContaining({ queryKey: ["network-history", 168] }));
    act(() => vi.advanceTimersByTime(15_000));
    expect(onClose).not.toHaveBeenCalled();
  });

  it("does not close when clicking inside the dialog", () => {
    const onClose = vi.fn();
    render(<NetworkHistory onClose={onClose} />);
    fireEvent.click(screen.getByRole("dialog"));
    expect(onClose).not.toHaveBeenCalled();
  });
});
