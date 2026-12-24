import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { api, ApiError } from "@/lib/api";
import { SavedDocument } from "@/lib/workspace/savedDocument";
import { SavedNotice } from "../SavedNotice";

describe("SavedNotice", () => {
  it("offers the two choices after a conflict and Replace it for an unreadable document", async () => {
    const get = vi.spyOn(api, "getSavedWorkspace").mockResolvedValue({ data: "x", revision: 1 });
    const put = vi.spyOn(api, "putSavedWorkspace").mockRejectedValueOnce(new ApiError("stale", 409));
    const doc = new SavedDocument<string>("workspace:test", (raw) => (raw === "bad" ? null : (raw as string)), "d");
    await doc.load();
    const { container } = render(<SavedNotice document={doc} />);
    expect(container).toBeEmptyDOMElement();

    await act(async () => {
      doc.set("mine");
      await doc.flush();
    });
    screen.getByText("Changed in another tab");
    put.mockResolvedValue({ revision: 2 });
    await act(async () => void fireEvent.click(screen.getByRole("button", { name: "Keep mine" })));
    expect(put).toHaveBeenLastCalledWith("workspace:test", { data: "mine", revision: 1, force: true });
    expect(container).toBeEmptyDOMElement();

    get.mockResolvedValue({ data: "bad", revision: 3 });
    await act(() => doc.loadTheirs());
    await act(async () => void fireEvent.click(screen.getByRole("button", { name: "Replace it" })));
    expect(put).toHaveBeenLastCalledWith("workspace:test", { data: "d", revision: 3, force: true });
  });

  it("loads theirs on request, and shows the not-saved line without buttons", async () => {
    const get = vi.spyOn(api, "getSavedWorkspace").mockResolvedValue({ data: "old", revision: 1 });
    const put = vi.spyOn(api, "putSavedWorkspace").mockRejectedValueOnce(new ApiError("stale", 409));
    const doc = new SavedDocument<string>("workspace:test", (raw) => raw as string, "d");
    await doc.load();
    const { container } = render(<SavedNotice document={doc} />);
    await act(async () => {
      doc.set("mine");
      await doc.flush();
    });

    get.mockResolvedValue({ data: "theirs", revision: 2 });
    await act(async () => void fireEvent.click(screen.getByRole("button", { name: "Load theirs" })));
    expect(doc.snapshot.value).toBe("theirs");
    expect(container).toBeEmptyDOMElement();

    put.mockRejectedValueOnce(new ApiError("too large", 413));
    await act(async () => {
      doc.set("big");
      await doc.flush();
    });
    screen.getByText("Not saved. Trying again.");
    expect(screen.queryByRole("button")).toBeNull();
  });
});
