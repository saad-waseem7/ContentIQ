import { act, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { it, expect, vi, beforeEach } from "vitest";
import RecommendPage from "../page";
import { UserProvider } from "@/lib/UserContext";
import { RecommendationProvider } from "@/lib/RecommendationContext";
import { clearApiCache } from "@/lib/api";

const TEST_USER_ID = "test-user-123";
const REC_ID = "rec-abc";

function renderPage(userId = TEST_USER_ID) {
  return render(
    <UserProvider initialUserId={userId}>
      <RecommendationProvider>
        <RecommendPage />
      </RecommendationProvider>
    </UserProvider>
  );
}

function mockRecommendationResponse(status = "proposed") {
  return {
    ok: true,
    json: async () => ({
      id: REC_ID, idea_text: "[carousel / story hook / transformation] Test idea text.",
      format: "carousel", best_time: "Tuesday 7-9pm", rationale: "Beat your median by 2x.",
      predicted_score: 0.62, status, created_at: "2026-01-01T00:00:00Z",
    }),
  };
}

beforeEach(() => {
  clearApiCache();
  global.fetch = vi.fn();
});

it("shows a prompt when no user_id is set", () => {
  render(
    <UserProvider initialUserId="">
      <RecommendationProvider><RecommendPage /></RecommendationProvider>
    </UserProvider>
  );
  expect(screen.getByText(/enter a user id/i)).toBeInTheDocument();
});

it("generates and renders a recommendation, then marks it actioned", async () => {
  (global.fetch as any)
    .mockResolvedValueOnce(mockRecommendationResponse("proposed"))
    .mockResolvedValueOnce(mockRecommendationResponse("actioned"));

  renderPage();
  fireEvent.click(screen.getByRole("button", { name: /generate recommendation/i }));
  await waitFor(() => expect(screen.getByText(/Test idea text/i)).toBeInTheDocument());
  expect(screen.getByText(/62%/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /mark actioned/i }));
  await waitFor(() => expect(screen.getByText(/Marked as actioned/i)).toBeInTheDocument());
});

it("generates a recommendation and marks it dismissed", async () => {
  (global.fetch as any)
    .mockResolvedValueOnce(mockRecommendationResponse("proposed"))
    .mockResolvedValueOnce(mockRecommendationResponse("dismissed"));

  renderPage();
  fireEvent.click(screen.getByRole("button", { name: /generate recommendation/i }));
  await waitFor(() => expect(screen.getByText(/Test idea text/i)).toBeInTheDocument());

  fireEvent.click(screen.getByRole("button", { name: /^dismiss$/i }));
  await waitFor(() => expect(screen.getByText(/^Dismissed$/i)).toBeInTheDocument());
});

it("shows an error message when generation fails", async () => {
  (global.fetch as any).mockResolvedValueOnce({ ok: false, status: 502, json: async () => ({ detail: "LLM failed" }) });
  renderPage();
  fireEvent.click(screen.getByRole("button", { name: /generate recommendation/i }));
  await waitFor(() => expect(screen.getByRole("alert")).toBeInTheDocument());
  expect(screen.getByText(/Couldn't generate a recommendation/i)).toBeInTheDocument();
});

it("shows the 60-second wait instead of raw error details when generation is rate limited", async () => {
  vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify({ detail: "raw provider error" }), {
    status: 429,
    headers: { "Retry-After": "60", "Content-Type": "application/json" },
  }));

  renderPage();
  fireEvent.click(screen.getByRole("button", { name: /generate recommendation/i }));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("Recommendation limit reached. Wait 60 seconds before trying again.");
  expect(alert).not.toHaveTextContent(/raw provider error|request failed|429/i);
});

it("Clear removes the recommendation from the page without any additional API call", async () => {
  (global.fetch as any).mockResolvedValueOnce(mockRecommendationResponse("proposed"));
  renderPage();
  fireEvent.click(screen.getByRole("button", { name: /generate recommendation/i }));
  await waitFor(() => expect(screen.getByText(/Test idea text/i)).toBeInTheDocument());

  fireEvent.click(screen.getByRole("button", { name: /^clear$/i }));
  await waitFor(() => expect(screen.queryByText(/Test idea text/i)).not.toBeInTheDocument());
  expect((global.fetch as any).mock.calls.length).toBe(1);
});

function route(showPage: boolean) {
  return (
    <UserProvider initialUserId={TEST_USER_ID}>
      <RecommendationProvider>{showPage ? <RecommendPage /> : null}</RecommendationProvider>
    </UserProvider>
  );
}

it("keeps a completed recommendation across navigation under the same providers", async () => {
  (global.fetch as any).mockResolvedValueOnce(mockRecommendationResponse());
  const { rerender } = render(route(true));
  fireEvent.click(screen.getByRole("button", { name: /generate recommendation/i }));
  await screen.findByText(/Test idea text/i);
  rerender(route(false));
  expect(screen.queryByText(/Test idea text/i)).not.toBeInTheDocument();
  rerender(route(true));
  expect(screen.getByText(/Test idea text/i)).toBeInTheDocument();
  expect(fetch).toHaveBeenCalledTimes(1);
});

it("does not let a pending request from a previous page replace a newer card", async () => {
  let finish!: (value: Response) => void;
  vi.mocked(fetch).mockReturnValueOnce(new Promise<Response>(resolve => { finish = resolve; }));
  (global.fetch as any).mockResolvedValueOnce(mockRecommendationResponse());
  const { rerender } = render(route(true));
  fireEvent.click(screen.getByRole("button", { name: /generate recommendation/i }));
  rerender(route(false));
  rerender(route(true));
  fireEvent.click(screen.getByRole("button", { name: /generate recommendation/i }));
  await screen.findByText(/Test idea text/i);
  const old = await mockRecommendationResponse().json();
  await act(async () => finish(new Response(JSON.stringify({ ...old, id: "old", idea_text: "Old result" }))));
  expect(screen.queryByText("Old result")).not.toBeInTheDocument();
  expect(screen.getByText(/Test idea text/i)).toBeInTheDocument();
});

it("shows a recommendation card skeleton while generating, then the real card", async () => {
  let resolveFetch: (v: any) => void;
  const pending = new Promise((resolve) => { resolveFetch = resolve; });
  (global.fetch as any).mockReturnValueOnce(pending);

  renderPage();
  fireEvent.click(screen.getByRole("button", { name: /generate recommendation/i }));
  expect(screen.getByRole("status", { name: /generating recommendation/i })).toBeInTheDocument();
  expect(screen.getByText(/generating recommendation…/i)).toBeInTheDocument();

  resolveFetch!(mockRecommendationResponse("proposed"));
  await waitFor(() => expect(screen.getByText(/Test idea text/i)).toBeInTheDocument());
  expect(screen.queryByRole("status", { name: /generating recommendation/i })).not.toBeInTheDocument();
});