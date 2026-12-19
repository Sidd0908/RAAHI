import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { AskRaahi, MAX_QUESTION_CHARS, type AssistantResponse } from "./AskRaahi";

function reply(over: Partial<AssistantResponse> = {}): AssistantResponse {
  return {
    answer: "",
    summary: "Your connection to 14205 at Bareilly is at risk, so keep a backup ready.",
    details: ["The chance of missing 14205 is real: 31% normally, 40% if things go badly.", "13009 was 45 min late at LKO."],
    intent: "risk",
    is_simulated: true,
    is_what_if: false,
    notice: "Simulated train positions (demo), not live data.",
    facts_used: [],
    suggestions: ["Why?", "What should I do?"],
    context: { last_intent: "risk" },
    trip_id: "trip-1",
    engine: "rules",
    ...over,
  };
}

function mockFetch(...responses: Array<AssistantResponse | "fail">) {
  const fn = vi.fn();
  for (const r of responses) {
    fn.mockImplementationOnce(async () =>
      r === "fail"
        ? new Response("{}", { status: 500 })
        : new Response(JSON.stringify(r), { status: 200, headers: { "content-type": "application/json" } }),
    );
  }
  vi.stubGlobal("fetch", fn);
  return fn;
}

function openChat() {
  fireEvent.click(screen.getByRole("button", { name: "Open Ask RAAHI" }));
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("AskRaahi", () => {
  it("is a floating button that opens a chat window on the same page and closes with Esc", () => {
    render(<AskRaahi tripId="trip-1" baseUrl="http://api.test" />);
    expect(screen.queryByRole("dialog", { name: "Ask RAAHI" })).toBeNull();
    openChat();
    expect(screen.getByRole("dialog", { name: "Ask RAAHI" })).toBeInTheDocument();
    expect(screen.getByLabelText("Your question")).toHaveFocus();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Ask RAAHI" })).toBeNull();
    expect(screen.getByRole("button", { name: "Open Ask RAAHI" })).toHaveFocus();
  });

  it("keeps the conversation when minimised and shows an unread dot for answers that arrive meanwhile", async () => {
    let resolve: (r: Response) => void = () => {};
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>((r) => { resolve = r; })));
    render(<AskRaahi tripId="trip-1" baseUrl="http://api.test" />);
    openChat();
    fireEvent.click(screen.getByRole("button", { name: "Will I make my connection?" }));
    fireEvent.click(screen.getByRole("button", { name: "Minimise chat" }));
    resolve(new Response(JSON.stringify(reply()), { status: 200 }));
    expect(await screen.findByLabelText("New answer")).toBeInTheDocument();
    openChat();
    expect(screen.getByText("Will I make my connection?", { selector: ".ask-raahi-user" })).toBeInTheDocument();
    expect(screen.getByTestId("ask-raahi-answer")).toHaveTextContent("is at risk");
    expect(screen.queryByLabelText("New answer")).toBeNull();
  });

  it("sends the trip id, shows summary first then details, and one simulated badge per answer", async () => {
    const fetchMock = mockFetch(reply());
    render(<AskRaahi tripId="trip-1" baseUrl="http://api.test" />);
    openChat();
    fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "Will I make it?" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));

    const answer = await screen.findByTestId("ask-raahi-answer");
    expect(answer).toHaveTextContent("is at risk, so keep a backup ready");
    expect(answer).toHaveTextContent("13009 was 45 min late at LKO.");
    expect(answer.querySelectorAll(".badge-sim")).toHaveLength(1);
    expect(answer).not.toHaveTextContent("[SIMULATED]");

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("http://api.test/api/assistant");
    expect(JSON.parse(init.body)).toEqual({ question: "Will I make it?", trip_id: "trip-1" });
  });

  it("sends the previous topic with a follow-up chip and shows no badge for a live trip", async () => {
    const fetchMock = mockFetch(
      reply(),
      reply({ summary: "Here's how I worked out ORANGE:", intent: "why", is_simulated: false, notice: null,
              context: { last_intent: "why" } }),
    );
    render(<AskRaahi tripId="trip-1" baseUrl="http://api.test" />);
    openChat();
    fireEvent.click(screen.getByRole("button", { name: "Will I make my connection?" }));
    fireEvent.click(await screen.findByRole("button", { name: "Why?" }));

    await waitFor(() => expect(screen.getAllByTestId("ask-raahi-answer")).toHaveLength(2));
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({
      question: "Why?", trip_id: "trip-1", context: { last_intent: "risk" },
    });
    expect(screen.getAllByTestId("ask-raahi-answer")[1].querySelector(".badge-sim")).toBeNull();
  });

  it("shows a what-if tag and an unavailable message on errors", async () => {
    mockFetch(reply({ is_what_if: true, intent: "whatif" }), "fail");
    render(<AskRaahi tripId="trip-1" baseUrl="http://api.test" />);
    openChat();
    fireEvent.click(screen.getByRole("button", { name: "What if it gets 30 min later?" }));
    expect(await screen.findByText("What-if")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Your question"), { target: { value: "and then?" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByText(/helper is unavailable right now/)).toBeInTheDocument();
  });

  it("offers app-help questions without a trip, caps input, and is disabled offline", () => {
    const { rerender } = render(<AskRaahi baseUrl="http://api.test" />);
    openChat();
    expect(screen.getByRole("button", { name: "How do I track a journey?" })).toBeInTheDocument();
    expect(screen.getByLabelText("Your question")).toHaveAttribute("maxLength", String(MAX_QUESTION_CHARS));

    rerender(<AskRaahi baseUrl="http://api.test" isOffline />);
    expect(screen.getByLabelText("Your question")).toBeDisabled();
    expect(screen.getByRole("button", { name: "How do I track a journey?" })).toBeDisabled();
  });

  it("renders answers as text, never as HTML", async () => {
    mockFetch(reply({ summary: "<img src=x onerror=alert(1)>", details: [] }));
    render(<AskRaahi tripId="trip-1" baseUrl="http://api.test" />);
    openChat();
    fireEvent.click(screen.getByRole("button", { name: "Summarise my trip" }));
    const answer = await screen.findByTestId("ask-raahi-answer");
    expect(answer.querySelector("img")).toBeNull();
    expect(answer).toHaveTextContent("<img src=x onerror=alert(1)>");
  });
});
