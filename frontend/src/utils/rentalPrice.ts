export const MAX_RENTAL_PRICE_CENTS = 99999;

export function toRentalPriceCents(value: unknown): number | null {
  if (value === undefined || value === null) return null;
  if (typeof value === "boolean") {
    throw new Error("Rental price target must be a positive monetary amount.");
  }
  const raw = typeof value === "string" ? value.trim() : typeof value === "number" ? String(value) : "";
  if (!raw || (typeof value !== "string" && typeof value !== "number")) {
    throw new Error("Rental price target must be a valid number.");
  }
  if (typeof value === "number" && !Number.isFinite(value)) {
    throw new Error("Rental price target must be a finite number.");
  }
  if (!/^\d+(?:\.\d{1,2})?$/.test(raw)) {
    throw new Error("Rental price target must be between $0.01 and $999.99 with at most 2 decimal places.");
  }
  const [wholePart, fracPart = ""] = raw.split(".");
  const cents = Number(wholePart) * 100 + Number(fracPart.padEnd(2, "0"));
  if (!Number.isSafeInteger(cents) || cents < 1 || cents > MAX_RENTAL_PRICE_CENTS) {
    throw new Error("Rental price target must be between $0.01 and $999.99.");
  }
  return cents;
}

export function normalizeTargetRentalPrice(value: unknown): number | null {
  const cents = toRentalPriceCents(value);
  return cents === null ? null : Math.round(cents) / 100;
}

export function isValidTargetRentalPrice(value: unknown): boolean {
  try {
    toRentalPriceCents(value);
    return true;
  } catch {
    return false;
  }
}

export function formatRentalPrice(value: number): string {
  return `$${value.toFixed(2)}`;
}
