import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import NetworkWidget from "../NetworkWidget";

vi.mock("../../../hooks/useNetwork", () => ({
  useNetwork: vi.fn(),
}));
vi.mock("../../StaleIndicator", () => ({
  default: () => null,
}));
vi.mock("../NetworkHistory", () => ({
  default: () => <div role="dialog">history</div>,
}));

import { useNetwork } from "../../../hooks/useNetwork";

const NOW = new Date().toISOString();

function target(overrides) {
  return {
    target: "tv",
    label: "TV",
    kind: "lan",
    status: "green",
    rtt_ms: 4.2,
    loss_pct: 0,
    checked_at: NOW,
    history: [
      { rtt_ms: 4, loss_pct: 0 },
      { rtt_ms: null, loss_pct: 100 },
      { rtt_ms: 5, loss_pct: 0 },
    ],
    ...overrides,
  };
}

function wifi(overrides) {
  return {
    target: "tv",
    device: "TV",
    node: "Orbi satellite",
    signal: 62,
    roams: [],
    roam_count_hour: 0,
    recent_roam: false,
    flapping: false,
    ...overrides,
  };
}

function mockData(data) {
  useNetwork.mockReturnValue({ data, isLoading: false, isError: false });
}

function card(container) {
  return container.firstChild;
}

describe("NetworkWidget", () => {
  it("shows loading state", () => {
    useNetwork.mockReturnValue({ data: null, isLoading: true, isError: false });
    render(<NetworkWidget />);
    expect(screen.getByText("Checking network...")).toBeInTheDocument();
  });

  it("shows empty state on error", () => {
    useNetwork.mockReturnValue({ data: null, isLoading: false, isError: true });
    render(<NetworkWidget />);
    expect(screen.getByText("No network data yet")).toBeInTheDocument();
  });

  it("renders status, latency and the TV's Wi-Fi node", () => {
    mockData({
      targets: [
        target(),
        target({ target: "netflix", label: "Netflix", kind: "internet", status: "red", rtt_ms: null }),
      ],
      wifi: [wifi()],
    });
    render(<NetworkWidget />);
    expect(screen.getByText("4 ms")).toBeInTheDocument();
    expect(screen.getByText(/via Orbi satellite · 62%/)).toBeInTheDocument();
    expect(screen.getByText("down")).toBeInTheDocument();
    expect(screen.getByLabelText("red")).toBeInTheDocument();
  });

  it("shows loss alongside latency", () => {
    mockData({ targets: [target({ loss_pct: 15, status: "yellow" })], wifi: [wifi()] });
    render(<NetworkWidget />);
    expect(screen.getByText("4 ms · 15% loss")).toBeInTheDocument();
  });

  it("does not flash without a roam", () => {
    mockData({ targets: [target()], wifi: [wifi()] });
    const { container } = render(<NetworkWidget />);
    expect(card(container).className).not.toMatch(/flash|flapping/);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("flashes after a recent roam", () => {
    mockData({
      targets: [target()],
      wifi: [
        wifi({
          recent_roam: true,
          roam_count_hour: 1,
          roams: [{ at: NOW, from: "Orbi router", to: "Orbi satellite" }],
        }),
      ],
    });
    const { container } = render(<NetworkWidget />);
    expect(card(container).className).toMatch(/flash/);
    expect(screen.getByRole("alert")).toHaveTextContent("TV switched Orbi router → Orbi satellite 0 min ago");
  });

  it("names the Pi on its router row and in its alert", () => {
    mockData({
      targets: [target({ target: "router", label: "Orbi router" })],
      wifi: [
        wifi({
          target: "router",
          device: "Pi",
          signal: 70,
          recent_roam: true,
          roams: [{ at: NOW, from: "Orbi router", to: "Orbi satellite" }],
        }),
      ],
    });
    render(<NetworkWidget />);
    expect(screen.getByText(/Pi via Orbi satellite · 70%/)).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Pi switched Orbi router → Orbi satellite");
  });

  it("flashes faster and counts switches when flapping", () => {
    mockData({
      targets: [target()],
      wifi: [
        wifi({
          flapping: true,
          roam_count_hour: 4,
          roams: [{ at: NOW, from: "A", to: "B" }],
        }),
      ],
    });
    const { container } = render(<NetworkWidget />);
    expect(card(container).className).toMatch(/flapping/);
    expect(screen.getByRole("alert")).toHaveTextContent("4 switches in the last hour");
  });

  it("opens the history popup from the chart icon", () => {
    mockData({ targets: [target()], wifi: [] });
    render(<NetworkWidget />);
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByLabelText("Show network history"));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });
});
