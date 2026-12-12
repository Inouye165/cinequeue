import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ActionConfirmationModal, type PendingActionItem } from "../ActionConfirmationModal";

describe("ActionConfirmationModal", () => {
  it("renders destructive actions distinctly, displays rental price targets, and supports partial selection", async () => {
    const items: PendingActionItem[] = [
      {
        id: "del_550",
        tmdb_id: 550,
        media_type: "movie",
        title: "Fight Club",
        rating: 0,
        action_type: "remove_item",
        destructive: true,
        checked: true,
      },
      {
        id: "mon_438631",
        tmdb_id: 438631,
        media_type: "movie",
        title: "Dune",
        rating: 0,
        action_type: "add_monitoring",
        status: "following",
        target_rental_price: 3,
        checked: true,
      },
    ];

    const onConfirm = vi.fn().mockResolvedValue(undefined);
    render(
      <ActionConfirmationModal
        isOpen={true}
        onClose={vi.fn()}
        proposedItems={items}
        onConfirm={onConfirm}
      />
    );

    const dialog = screen.getByRole("dialog");
    expect(dialog.getAttribute("aria-modal")).toBe("true");
    expect(dialog.getAttribute("aria-labelledby")).toBeTruthy();
    expect(screen.getByText(/Destructive/i)).toBeTruthy();
    expect(screen.getByText(/\$3\.00/)).toBeTruthy();

    // Destructive items should not render a star rating selector
    expect(screen.queryByRole("button", { name: /Rate 5 stars/i })).toBeNull();

    // Deselect Fight Club removal, keep Dune monitoring
    const fightClubCheckbox = screen.getByRole("checkbox", { name: /Fight Club/i });
    fireEvent.click(fightClubCheckbox);

    fireEvent.click(screen.getByRole("button", { name: /Confirm & Apply \(1\)/i }));
    await waitFor(() => expect(onConfirm).toHaveBeenCalledTimes(1));
    expect(onConfirm.mock.calls[0][0]).toHaveLength(1);
    expect(onConfirm.mock.calls[0][0][0].title).toBe("Dune");
  });

  it("preserves multiple compatible actions for the same movie and prevents double-submit", async () => {
    const items: PendingActionItem[] = [
      {
        id: "rate_550",
        tmdb_id: 550,
        media_type: "movie",
        title: "Fight Club",
        rating: 5,
        action_type: "rate_movie",
        checked: true,
      },
      {
        id: "own_550",
        tmdb_id: 550,
        media_type: "movie",
        title: "Fight Club",
        rating: 0,
        action_type: "update_status",
        status: "library",
        is_owned: true,
        owned_format: "hard_copy",
        checked: true,
      },
    ];

    let resolveConfirm!: () => void;
    const onConfirm = vi.fn(
      (_confirmed: PendingActionItem[]) =>
        new Promise<void>((resolve) => {
          resolveConfirm = resolve;
        })
    );

    const onClose = vi.fn();
    render(
      <ActionConfirmationModal
        isOpen={true}
        onClose={onClose}
        proposedItems={items}
        onConfirm={onConfirm}
      />
    );

    expect(screen.getByText(/Confirm Agent Actions \(2 Selected\)/i)).toBeTruthy();
    const confirmBtn = screen.getByRole("button", { name: /Confirm & Apply \(2\)/i });
    fireEvent.click(confirmBtn);
    fireEvent.click(confirmBtn);

    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(onConfirm.mock.calls[0][0]).toHaveLength(2);
    resolveConfirm();
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it("surfaces errors honestly without closing on failure and closes on Escape", async () => {
    const onClose = vi.fn();
    const onConfirm = vi.fn().mockRejectedValue(new Error("Sync conflict detected"));
    const items: PendingActionItem[] = [
      {
        id: "del_rating_550",
        tmdb_id: 550,
        media_type: "movie",
        title: "Fight Club",
        rating: 0,
        action_type: "delete_rating",
        destructive: true,
        checked: true,
      },
    ];

    render(
      <ActionConfirmationModal
        isOpen={true}
        onClose={onClose}
        proposedItems={items}
        onConfirm={onConfirm}
      />
    );

    fireEvent.click(screen.getByRole("button", { name: /Confirm & Apply \(1\)/i }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Sync conflict detected");
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("distinguishes omitted price (preserves target) from explicit Clear Target badge", async () => {
    const onConfirm = vi.fn().mockResolvedValue(undefined);
    const items: PendingActionItem[] = [
      {
        id: "add_omit",
        tmdb_id: 438631,
        media_type: "movie",
        title: "Dune",
        rating: 0,
        action_type: "add_monitoring",
        status: "queue",
        checked: true,
      },
      {
        id: "clear_explicit",
        tmdb_id: 550,
        media_type: "movie",
        title: "Fight Club",
        rating: 0,
        action_type: "update_monitoring",
        target_rental_price: null,
        clear_target_rental_price: true,
        checked: true,
      },
    ];

    render(
      <ActionConfirmationModal
        isOpen={true}
        onClose={vi.fn()}
        proposedItems={items}
        onConfirm={onConfirm}
      />
    );

    expect(screen.getByText("Clear Target")).toBeTruthy();
    expect(screen.getByText(/keeps existing price target/i)).toBeTruthy();

    // Type then clear back to empty on omitted add_monitoring -> remains undefined (never null!)
    const dunePriceInput = screen.getByLabelText("Rental price target for Dune") as HTMLInputElement;
    fireEvent.change(dunePriceInput, { target: { value: "4.00" } });
    fireEvent.change(dunePriceInput, { target: { value: "" } });

    fireEvent.click(screen.getByRole("button", { name: /Confirm & Apply \(2\)/i }));
    await waitFor(() => expect(onConfirm).toHaveBeenCalledTimes(1));

    const confirmed = onConfirm.mock.calls[0][0] as PendingActionItem[];
    expect(confirmed[0].target_rental_price).toBeUndefined();
    expect(confirmed[0].clear_target_rental_price).toBeFalsy();
    expect(confirmed[1].clear_target_rental_price).toBe(true);
    expect(confirmed[1].target_rental_price).toBeNull();
  });
});
