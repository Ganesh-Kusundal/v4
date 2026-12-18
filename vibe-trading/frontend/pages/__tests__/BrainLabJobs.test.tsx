import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { BrainLab } from "../BrainLab";
import { CYCLES, RUN, RUNNING, SUMMARY, TRIED, job } from "@/components/brain/__tests__/fixtures";

const apiMock = vi.hoisted(() => ({
  getBrainRuns: vi.fn(),
  getBrainRun: vi.fn(),
  getBrainCycles: vi.fn(),
  getBrainTried: vi.fn(),
  getBrainRunJobs: vi.fn(),
  getBrainMenu: vi.fn(),
  getBrainJob: vi.fn(),
  postBrainJob: vi.fn(),
  discardBrainProposal: vi.fn(),
  getChartHistory: vi.fn(),
}));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return { ...actual, api: apiMock };
});
vi.mock("@/components/backtest/ReplayPanel", () => ({ ReplayPanel: () => <div data-testid="replay" /> }));

const MENU = { menu: {}, grids: { sma_cross: { fast: [3, 5] }, mean_reversion: { period: [7, 14] } } };

beforeEach(() => {
  // Polling runs on fake timers; they also advance with real time so findBy/waitFor still work.
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.clearAllMocks();
  apiMock.getBrainRuns.mockResolvedValue({ runs: [{ ...SUMMARY, state: "running" }] });
  apiMock.getBrainRun.mockResolvedValue(RUNNING);
  apiMock.getBrainCycles.mockResolvedValue({ cycles: CYCLES });
  apiMock.getBrainTried.mockResolvedValue(TRIED);
  apiMock.getBrainRunJobs.mockResolvedValue({ jobs: [] });
  apiMock.getBrainMenu.mockResolvedValue(MENU);
  apiMock.postBrainJob.mockResolvedValue({ job_id: "j1" });
});

afterEach(() => {
  vi.useRealTimers();
});

async function renderReady() {
  const view = render(<BrainLab />);
  await screen.findByRole("region", { name: "Action" });
  return view;
}

const runSlice = () => screen.getByRole("button", { name: "Run next slice" });
const finalValidation = () => screen.getByRole("button", { name: "Final validation" });

it("Run next slice is enabled only when no job is pending, and disabled for an out, failed or finished run", async () => {
  await renderReady();
  expect(runSlice()).toBeEnabled();
  expect(finalValidation()).toBeEnabled();
  expect(screen.getByRole("button", { name: "Promote" })).toBeDisabled();
  cleanup();

  apiMock.getBrainRunJobs.mockResolvedValue({ jobs: [job("done", { job_id: "j0" }), job("pending")] });
  apiMock.getBrainJob.mockResolvedValue(job("pending"));
  await renderReady();
  expect(runSlice()).toBeDisabled();
  expect(finalValidation()).toBeDisabled();
  cleanup();

  apiMock.getBrainRunJobs.mockResolvedValue({ jobs: [] });
  for (const state of ["out", "failed", "finished"]) {
    apiMock.getBrainRun.mockResolvedValue({ ...RUN, state });
    await renderReady();
    expect(runSlice()).toBeDisabled();
    expect(finalValidation()).toBeDisabled();
    cleanup();
  }
});

it("Run next slice posts run_slice, tracks the job, and refetches the run when it is done", async () => {
  apiMock.getBrainJob.mockResolvedValueOnce(job("running")).mockResolvedValueOnce(job("done"));
  await renderReady();
  expect(apiMock.getBrainRun).toHaveBeenCalledTimes(1);

  fireEvent.click(runSlice());
  await waitFor(() => expect(apiMock.postBrainJob).toHaveBeenCalledWith("run_slice", "run-b", {}));
  const status = await screen.findByRole("status");
  await waitFor(() => expect(status).toHaveTextContent(/run_slice/));
  expect(status).toHaveTextContent(/running/);
  expect(status).toHaveTextContent("tradex-brain worker");
  expect(runSlice()).toBeDisabled();

  await act(() => vi.advanceTimersByTimeAsync(2000));
  await waitFor(() => expect(apiMock.getBrainRun).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
});

it("Final validation posts final_validate for the open run", async () => {
  apiMock.getBrainJob.mockResolvedValue(job("pending", { kind: "final_validate" }));
  await renderReady();
  fireEvent.click(finalValidation());
  await waitFor(() => expect(apiMock.postBrainJob).toHaveBeenCalledWith("final_validate", "run-b", {}));
});

it("a failed job shows its error", async () => {
  apiMock.getBrainJob.mockResolvedValue(job("failed", { error: "no lake bars for RELIANCE 5m" }));
  await renderReady();
  fireEvent.click(runSlice());
  expect(await screen.findByRole("alert")).toHaveTextContent("no lake bars for RELIANCE 5m");
});

it("a refused POST shows the envelope message", async () => {
  apiMock.postBrainJob.mockRejectedValue(new Error("payload names a result field"));
  await renderReady();
  fireEvent.click(runSlice());
  expect(await screen.findByRole("alert")).toHaveTextContent("payload names a result field");
  expect(apiMock.getBrainJob).not.toHaveBeenCalled();
});

it("Test posts test_proposal with the proposal id", async () => {
  apiMock.getBrainJob.mockResolvedValue(job("pending", { kind: "test_proposal" }));
  await renderReady();
  const card = screen.getByRole("article", { name: /proposal p3/i });
  fireEvent.click(within(card).getByRole("button", { name: "Test" }));
  await waitFor(() => expect(apiMock.postBrainJob).toHaveBeenCalledWith("test_proposal", "run-b", { proposal_id: "p3" }));
});

it("a running run with a proposal waiting says to test it before the next slice", async () => {
  await renderReady();
  expect(screen.getByRole("note")).toHaveTextContent(/test a proposal before running the next slice/i);
});

it("Discard calls the discard route and refetches; a 409 shows its message", async () => {
  apiMock.discardBrainProposal.mockResolvedValueOnce({ proposal_id: "p3", status: "discarded" });
  await renderReady();
  const discard = () => within(screen.getByRole("article", { name: /proposal p3/i })).getByRole("button", { name: "Discard" });
  fireEvent.click(discard());
  await waitFor(() => expect(apiMock.discardBrainProposal).toHaveBeenCalledWith("p3"));
  await waitFor(() => expect(apiMock.getBrainCycles).toHaveBeenCalledTimes(2));
  expect(apiMock.postBrainJob).not.toHaveBeenCalled();

  apiMock.discardBrainProposal.mockRejectedValueOnce(new Error("proposal is not proposed"));
  fireEvent.click(discard());
  expect(await screen.findByRole("alert")).toHaveTextContent("proposal is not proposed");
});

it("the start form posts start_run with no run id and selects the run it created", async () => {
  apiMock.getBrainRuns.mockResolvedValueOnce({ runs: [] }).mockResolvedValue({ runs: [{ ...SUMMARY, run_id: "run-new", state: "running" }] });
  apiMock.getBrainRun.mockImplementation(async (id: string) => ({ ...RUNNING, run_id: id }));
  apiMock.getBrainJob.mockResolvedValueOnce(job("running", { kind: "start_run", run_id: null }))
    .mockResolvedValueOnce(job("done", { kind: "start_run", run_id: "run-new" }));
  render(<BrainLab />);

  const form = await screen.findByRole("form", { name: "Start a run" });
  await waitFor(() => expect(within(form).getAllByRole("option", { name: "Mean reversion" })).toHaveLength(1));
  fireEvent.change(within(form).getByRole("combobox", { name: "Strategy" }), { target: { value: "mean_reversion" } });
  fireEvent.change(within(form).getByRole("textbox", { name: /symbols/i }), { target: { value: "reliance, TCS ,," } });
  fireEvent.change(within(form).getByLabelText("From"), { target: { value: "2024-01-01" } });
  fireEvent.change(within(form).getByLabelText("To"), { target: { value: "2026-12-17" } });
  fireEvent.change(within(form).getByRole("combobox", { name: "Timeframe" }), { target: { value: "15m" } });
  fireEvent.change(within(form).getByRole("combobox", { name: "Proposer" }), { target: { value: "model" } });
  fireEvent.click(within(form).getByRole("button", { name: "Start run" }));

  await waitFor(() => expect(apiMock.postBrainJob).toHaveBeenCalledWith("start_run", null, {
    strategy_id: "mean_reversion", symbols: ["RELIANCE", "TCS"], start: "2024-01-01", end: "2026-12-17",
    timeframe: "15m", proposer: "model",
  }));
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await waitFor(() => expect(apiMock.getBrainRun).toHaveBeenCalledWith("run-new"));
  expect(await screen.findByRole("region", { name: "Action" })).toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: "Run" })).toHaveValue("run-new");
  // The form keeps what was typed when the empty ledger turns into the run view.
  expect(within(screen.getByRole("form", { name: "Start a run" })).getByRole("textbox", { name: /symbols/i })).toHaveValue("reliance, TCS ,,");
});

it("a quick second click posts one job: the action locks before the POST answers", async () => {
  let answer: (v: { job_id: string }) => void = () => {};
  apiMock.postBrainJob.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
  apiMock.getBrainJob.mockResolvedValue(job("running"));
  await renderReady();
  fireEvent.click(runSlice());
  fireEvent.click(runSlice());
  fireEvent.click(within(screen.getByRole("article", { name: /proposal p3/i })).getByRole("button", { name: "Test" }));
  expect(runSlice()).toBeDisabled();
  await act(async () => answer({ job_id: "j1" }));
  expect(apiMock.postBrainJob).toHaveBeenCalledTimes(1);
});

it("a refused POST unlocks the actions again", async () => {
  apiMock.postBrainJob.mockRejectedValueOnce(new Error("run is not running"));
  await renderReady();
  fireEvent.click(runSlice());
  expect(await screen.findByRole("alert")).toHaveTextContent("run is not running");
  expect(runSlice()).toBeEnabled();
});

it("a double-clicked Start run starts one run", async () => {
  let answer: (v: { job_id: string }) => void = () => {};
  apiMock.getBrainRuns.mockResolvedValue({ runs: [] });
  apiMock.postBrainJob.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
  apiMock.getBrainJob.mockResolvedValue(job("running", { kind: "start_run", run_id: null }));
  render(<BrainLab />);
  const form = await screen.findByRole("form", { name: "Start a run" });
  await within(form).findByRole("option", { name: "Mean reversion" });
  fireEvent.change(within(form).getByRole("textbox", { name: /symbols/i }), { target: { value: "TCS" } });
  fireEvent.change(within(form).getByLabelText("From"), { target: { value: "2024-01-01" } });
  fireEvent.change(within(form).getByLabelText("To"), { target: { value: "2024-06-30" } });
  const start = within(form).getByRole("button", { name: "Start run" });
  fireEvent.click(start);
  fireEvent.click(start);
  await act(async () => answer({ job_id: "j9" }));
  expect(apiMock.postBrainJob).toHaveBeenCalledTimes(1);
});

it("New run beside the picker posts start_run with no run id", async () => {
  apiMock.getBrainJob.mockResolvedValue(job("pending", { kind: "start_run", run_id: null }));
  await renderReady();
  fireEvent.click(screen.getByRole("button", { name: "New run" }));
  const form = await screen.findByRole("form", { name: "Start a run" });
  await within(form).findByRole("option", { name: "Baseline" });
  fireEvent.change(within(form).getByRole("textbox", { name: /symbols/i }), { target: { value: "INFY" } });
  fireEvent.change(within(form).getByLabelText("From"), { target: { value: "2024-01-01" } });
  fireEvent.change(within(form).getByLabelText("To"), { target: { value: "2024-06-30" } });
  fireEvent.click(within(form).getByRole("button", { name: "Start run" }));
  await waitFor(() => expect(apiMock.postBrainJob).toHaveBeenCalledWith("start_run", null, expect.objectContaining({ strategy_id: "sma_cross", symbols: ["INFY"] })));
});

it("Discard works on a run that cannot take jobs, and a second click waits for the first", async () => {
  let answer: (v: unknown) => void = () => {};
  apiMock.getBrainRun.mockResolvedValue(RUN); // finished: no jobs, but discarding writes none
  apiMock.discardBrainProposal.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
  await renderReady();
  const discard = () => within(screen.getByRole("article", { name: /proposal p3/i })).getByRole("button", { name: "Discard" });
  expect(within(screen.getByRole("article", { name: /proposal p3/i })).getByRole("button", { name: "Test" })).toBeDisabled();
  fireEvent.click(discard());
  fireEvent.click(discard());
  expect(discard()).toBeDisabled();
  await act(async () => answer({ proposal_id: "p3", status: "discarded" }));
  expect(apiMock.discardBrainProposal).toHaveBeenCalledTimes(1);
  await waitFor(() => expect(apiMock.getBrainCycles).toHaveBeenCalledTimes(2));
});

it("a pending job found after a reload is tracked to the end", async () => {
  apiMock.getBrainRunJobs.mockResolvedValueOnce({ jobs: [job("running", { kind: "test_proposal" })] }).mockResolvedValue({ jobs: [] });
  apiMock.getBrainJob.mockResolvedValueOnce(job("running", { kind: "test_proposal" })).mockResolvedValue(job("done", { kind: "test_proposal" }));
  await renderReady();
  expect(await screen.findByRole("status")).toHaveTextContent(/test_proposal/);
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await waitFor(() => expect(apiMock.getBrainRun).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
});

it("polling stops on unmount", async () => {
  apiMock.getBrainJob.mockResolvedValue(job("running"));
  const view = await renderReady();
  fireEvent.click(runSlice());
  await waitFor(() => expect(apiMock.getBrainJob).toHaveBeenCalledTimes(1));
  view.unmount();
  await act(() => vi.advanceTimersByTimeAsync(10_000));
  expect(apiMock.getBrainJob).toHaveBeenCalledTimes(1);
});

it("switching to another run stops following the old run's job", async () => {
  apiMock.getBrainRuns.mockResolvedValue({ runs: [{ ...SUMMARY, state: "running" }, { ...SUMMARY, run_id: "run-a", state: "running" }] });
  apiMock.getBrainRun.mockImplementation(async (id: string) => ({ ...RUNNING, run_id: id }));
  apiMock.getBrainJob.mockResolvedValue(job("running"));
  await renderReady();
  fireEvent.click(runSlice());
  await waitFor(() => expect(apiMock.getBrainJob).toHaveBeenCalledTimes(1));
  fireEvent.change(screen.getByRole("combobox", { name: "Run" }), { target: { value: "run-a" } });
  await waitFor(() => expect(apiMock.getBrainRun).toHaveBeenLastCalledWith("run-a"));
  await act(() => vi.advanceTimersByTimeAsync(10_000));
  expect(apiMock.getBrainJob).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("status")).toBeNull();
});

it("a job POST that answers after unmount starts no polling", async () => {
  let answer: (v: { job_id: string }) => void = () => {};
  apiMock.postBrainJob.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
  apiMock.getBrainJob.mockResolvedValue(job("running"));
  const view = await renderReady();
  fireEvent.click(runSlice());
  await waitFor(() => expect(apiMock.postBrainJob).toHaveBeenCalled());
  view.unmount();
  await act(async () => answer({ job_id: "j1" }));
  await act(() => vi.advanceTimersByTimeAsync(10_000));
  expect(apiMock.getBrainJob).not.toHaveBeenCalled();
});
