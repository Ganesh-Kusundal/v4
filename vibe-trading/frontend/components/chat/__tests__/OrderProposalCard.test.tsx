import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { OrderProposalCard } from "@/components/chat/OrderProposalCard";
import { api, type ChatOrderProposal } from "@/lib/api";

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    api: {
      ...actual.api,
      confirmOrderProposal: vi.fn(),
    },
  };
});

const mocked = api as unknown as { confirmOrderProposal: ReturnType<typeof vi.fn> };

function proposal(overrides: Partial<ChatOrderProposal> = {}): ChatOrderProposal {
  return {
    proposal_id: "prop_test123",
    confirmation_token: "confirm_testtoken123",
    expires_at: new Date(Date.now() + 4 * 60_000).toISOString(),
    instrument: "NSE:TCS",
    side: "BUY",
    quantity: 10,
    order_type: "LIMIT",
    product: "CNC",
    price: 2500,
    trigger_price: null,
    status: "pending_confirmation",
    note: "Order proposal created for human review only. No order has been transmitted to any broker.",
    ...overrides,
  };
}

describe("OrderProposalCard", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("confirms through the shared route and shows the order id", async () => {
    mocked.confirmOrderProposal.mockResolvedValue({
      order_id: "ord-42",
      status: "OPEN",
      proposal_id: "prop_test123",
      source: "chat",
    });
    render(<OrderProposalCard proposal={proposal()} />);

    expect(screen.getByText(/NSE:TCS/)).toBeInTheDocument();
    expect(screen.getByText(/BUY 10/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /confirm order/i }));

    await waitFor(() => expect(mocked.confirmOrderProposal).toHaveBeenCalledWith("confirm_testtoken123"));
    expect(await screen.findByText(/ord-42/)).toBeInTheDocument();
  });

  it("surfaces the core refusal detail", async () => {
    mocked.confirmOrderProposal.mockRejectedValue(new Error("broker bracket unsupported"));
    render(<OrderProposalCard proposal={proposal()} />);

    fireEvent.click(screen.getByRole("button", { name: /confirm order/i }));

    expect(await screen.findByText(/broker bracket unsupported/)).toBeInTheDocument();
  });

  it("parent-settled submitted receipt keeps card settled and notifies parent (I5)", async () => {
    mocked.confirmOrderProposal.mockResolvedValue({
      order_id: "ord-7",
      status: "OPEN",
      proposal_id: "prop_test123",
      source: "chat",
    });
    const onConfirmed = vi.fn();
    const { rerender } = render(
      <OrderProposalCard proposal={proposal()} submitted={null} onConfirmed={onConfirmed} />,
    );
    fireEvent.click(screen.getByRole("button", { name: /confirm order/i }));
    await waitFor(() => expect(onConfirmed).toHaveBeenCalledWith({ orderId: "ord-7", status: "OPEN" }));
    // Parent syncs the receipt back down (remount-equivalent rerender): the
    // card stays settled and Confirm never re-arms.
    rerender(
      <OrderProposalCard
        proposal={proposal()}
        submitted={{ orderId: "ord-7", status: "OPEN" }}
        onConfirmed={onConfirmed}
      />,
    );
    expect(screen.queryByRole("button", { name: /confirm order/i })).not.toBeInTheDocument();
    expect(screen.getByTestId("order-confirmed")).toBeInTheDocument();
  });

  it("disables confirm for an expired proposal", () => {
    render(
      <OrderProposalCard
        proposal={proposal({ expires_at: new Date(Date.now() - 60_000).toISOString() })}
      />,
    );
    expect(screen.getByRole("button", { name: /confirm order/i })).toBeDisabled();
    expect(screen.getByTestId("order-expired")).toBeInTheDocument();
  });
});
