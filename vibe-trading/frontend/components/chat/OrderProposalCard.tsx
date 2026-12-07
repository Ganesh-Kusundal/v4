import { memo, useState } from "react";
import { api, type ChatOrderProposal } from "@/lib/api";
import { cn } from "@/lib/utils";

interface Props {
  proposal: ChatOrderProposal;
  /**
   * I5: parent-owned settled state. When the parent (chat timeline) records
   * a confirmation, it passes the receipt back down so the card stays
   * settled across remounts instead of re-arming its Confirm button from
   * local state alone. Omit for uncontrolled (standalone) use.
   */
  submitted?: { orderId: string; status: string } | null;
  /** Called once after a successful confirm so the parent can sync/settle
   *  the pending proposal (clear it from the pending set). */
  onConfirmed?: (result: { orderId: string; status: string }) => void;
}

/**
 * Renders a guarded `propose_order` result from the agent. Confirming calls
 * the shared `/api/orders/confirm` route, which submits through core exactly
 * once with the proposal idempotency key. Nothing reaches a broker before
 * the user presses Confirm.
 */
export const OrderProposalCard = memo(function OrderProposalCard({ proposal, submitted, onConfirmed }: Props) {
  const [busy, setBusy] = useState(false);
  const [confirmedLocal, setConfirmedLocal] = useState<{ orderId: string; status: string } | null>(null);
  // Parent-settled state wins; local state is the uncontrolled fallback.
  const confirmed = submitted ?? confirmedLocal;
  const [error, setError] = useState<string | null>(null);
  const expired = !confirmed && Date.parse(proposal.expires_at) <= Date.now();

  const handleConfirm = async () => {
    setBusy(true);
    setError(null);
    try {
      const result = await api.confirmOrderProposal(proposal.confirmation_token);
      const next = { orderId: result.order_id, status: result.status };
      if (submitted === undefined) setConfirmedLocal(next);
      onConfirmed?.(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Confirmation failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="rounded-lg border border-warning/40 bg-card p-4 space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm font-semibold text-foreground">Order proposal</span>
        <span className="font-mono text-[11px] text-muted-foreground">
          Expires {new Date(proposal.expires_at).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" })}
        </span>
      </div>
      <div className="text-sm font-medium text-foreground">
        {`${proposal.side} ${proposal.quantity} ${proposal.instrument}`}
      </div>
      <div className="font-mono text-[11px] text-muted-foreground">
        {`${proposal.order_type} · ${proposal.product}`}
        {proposal.price != null ? ` · Price ${proposal.price}` : ""}
        {proposal.trigger_price != null ? ` · Trigger ${proposal.trigger_price}` : ""}
      </div>
      <p className="text-[11px] leading-relaxed text-muted-foreground">{proposal.note}</p>

      {confirmed ? (
        <div data-testid="order-confirmed" className="text-xs font-medium text-success">
          Order {confirmed.orderId} · {confirmed.status} submitted.
        </div>
      ) : expired ? (
        <>
          <p data-testid="order-expired" className="text-xs font-medium text-danger">This proposal has expired. Nothing was submitted.</p>
          <button
            type="button"
            disabled
            className="cursor-not-allowed rounded-md bg-success px-3 py-1.5 text-xs font-medium text-white opacity-50"
          >
            Confirm order
          </button>
        </>
      ) : (
        <button
          type="button"
          disabled={busy}
          onClick={() => void handleConfirm()}
          className={cn(
            "rounded-md bg-success px-3 py-1.5 text-xs font-medium text-white transition-opacity hover:opacity-90",
            busy && "cursor-wait opacity-60",
          )}
        >
          {busy ? "Confirming…" : "Confirm order"}
        </button>
      )}
      {error ? (
        <p role="alert" className="text-xs font-medium text-danger">
          {error}
        </p>
      ) : null}
    </div>
  );
});
