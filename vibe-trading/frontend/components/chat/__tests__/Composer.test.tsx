import { memo } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import i18n from "../../../i18n";
import { Composer } from "../Composer";
import { toast } from "sonner";
import { MAX_MESSAGE_CHARS } from "@/lib/chatPrompt";

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

const baseProps = {
  streaming: false,
  hasCompletedTurn: false,
  showExport: false,
  canExport: false,
  onSubmit: vi.fn(),
  onCancel: vi.fn(),
  onExport: vi.fn(),
};

describe("Composer", () => {
  it("retains oversized input and gives an actionable error", () => {
    render(<Composer {...baseProps} />);
    const textarea = screen.getByRole("textbox");
    const prompt = "x".repeat(MAX_MESSAGE_CHARS + 1);
    fireEvent.change(textarea, { target: { value: prompt } });
    fireEvent.keyDown(textarea, { key: "Enter", code: "Enter" });
    expect(baseProps.onSubmit).not.toHaveBeenCalled();
    expect(textarea).toHaveValue(prompt);
    expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("Shorten it"));
  });

  it("accepts the exact Unicode code point boundary", () => {
    render(<Composer {...baseProps} />);
    const prompt = "📈".repeat(MAX_MESSAGE_CHARS);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: prompt } });
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter", code: "Enter" });
    expect(baseProps.onSubmit).toHaveBeenCalledWith(prompt);
  });

  beforeAll(async () => {
    await i18n.changeLanguage("en");
  });

  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("does not submit Enter during composition or immediately after compositionend", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 6, 30, 12));
    render(<Composer {...baseProps} />);
    const textarea = screen.getByRole("textbox");

    fireEvent.change(textarea, { target: { value: "你好" } });
    fireEvent.compositionStart(textarea);
    fireEvent.keyDown(textarea, { key: "Enter", code: "Enter" });
    expect(baseProps.onSubmit).not.toHaveBeenCalled();

    fireEvent.compositionEnd(textarea);
    fireEvent.keyDown(textarea, { key: "Enter", code: "Enter" });
    expect(baseProps.onSubmit).not.toHaveBeenCalled();

    vi.advanceTimersByTime(81);
    fireEvent.keyDown(textarea, { key: "Enter", code: "Enter" });
    expect(baseProps.onSubmit).toHaveBeenCalledTimes(1);
    expect(baseProps.onSubmit).toHaveBeenCalledWith("你好");
  });

  it("keeps composer keystrokes inside the composer render boundary", async () => {
    let messageListRenderCount = 0;
    const MessageListProbe = memo(function MessageListProbe() {
      messageListRenderCount += 1;
      return <div>message list</div>;
    });
    const user = userEvent.setup();

    render(
      <>
        <MessageListProbe />
        <Composer {...baseProps} />
      </>,
    );
    expect(messageListRenderCount).toBe(1);

    await user.type(screen.getByRole("textbox"), "local composer state");

    expect(messageListRenderCount).toBe(1);
  });
});
