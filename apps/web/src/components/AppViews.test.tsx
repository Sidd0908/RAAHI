import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { BackupsView, HomeView, HowView, SettingsView, Sidebar, WhatWeFound, hhmm } from "./AppViews";

describe("app views", () => {
  it("Sidebar lists every screen, marks the current one and reports changes", () => {
    const onChange = vi.fn();
    render(<Sidebar view="trip" onChange={onChange} alertCount={3} christmas={false} />);
    for (const name of ["My trips", "Add trip", "Trip status", "Alerts", "Backups", "How it works", "Settings"]) {
      expect(screen.getByRole("button", { name: new RegExp(name, "i") })).toBeInTheDocument();
    }
    expect(screen.getByRole("button", { name: /Trip status/i })).toHaveAttribute("aria-current", "page");
    fireEvent.click(screen.getByRole("button", { name: /Backups/i }));
    expect(onChange).toHaveBeenCalledWith("backups");
  });

  it("Home shows an honest empty state and an add-trip button", () => {
    const onGo = vi.fn();
    render(<HomeView trip={null} alerts={undefined} onGo={onGo} />);
    expect(screen.getByText(/No trips yet/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Add a trip/i }));
    expect(onGo).toHaveBeenCalledWith("add");
  });

  it("Backups and What we found ask for a trip when there is none", () => {
    const onGo = vi.fn();
    render(<BackupsView trip={null} onGoAdd={onGo} />);
    fireEvent.click(screen.getByRole("button", { name: /Add a trip/i }));
    expect(onGo).toHaveBeenCalled();
    render(<WhatWeFound trip={null} />);
    expect(screen.getAllByText(/What we found/i).length).toBeGreaterThan(0);
  });

  it("How it works uses the alert-policy thresholds and states the limits", () => {
    render(<HowView />);
    expect(screen.getByText(/Bad-day chance 30% to 60%/i)).toBeInTheDocument();
    expect(screen.getByText(/does not book tickets or confirm seats/i)).toBeInTheDocument();
  });

  it("Settings toggles the Christmas theme", () => {
    const onChristmas = vi.fn();
    render(<SettingsView trip={null} christmas={false} onChristmas={onChristmas} />);
    fireEvent.click(screen.getByRole("switch", { name: /Christmas theme/i }));
    expect(onChristmas).toHaveBeenCalledWith(true);
  });

  it("Settings shows theme previews and only real motion switches", () => {
    const onChristmas = vi.fn();
    const onMotion = vi.fn();
    render(
      <SettingsView
        trip={null}
        christmas={false}
        onChristmas={onChristmas}
        motion={{ train: true, snow: false, reduce: false }}
        onMotion={onMotion}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Christmas: Midnight Express/i }));
    expect(onChristmas).toHaveBeenCalledWith(true);
    expect(screen.getByRole("switch", { name: /Snowfall/i })).toHaveAttribute("aria-checked", "false");
    fireEvent.click(screen.getByRole("switch", { name: /Reduced motion/i }));
    expect(onMotion).toHaveBeenCalledWith("reduce", true);
  });

  it("hhmm extracts the clock time from an ISO string", () => {
    expect(hhmm("2026-12-20T01:15:00+05:30")).toBe("01:15");
    expect(hhmm(null)).toBe("--:--");
  });
});
