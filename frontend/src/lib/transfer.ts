import type { TransferInfo } from "../api/types";

const UNITS = ["o", "Ko", "Mo", "Go", "To"];

/** Taille en base 1024, une decimale, virgule francaise : "1,2 Go". */
export function formatBytes(bytes: number): string {
  let value = Math.max(0, bytes);
  let unit = 0;
  while (value >= 1024 && unit < UNITS.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const text = unit === 0 ? String(Math.round(value)) : value.toFixed(1).replace(".", ",");
  return `${text} ${UNITS[unit]}`;
}

/** Temps restant arrondi : "reste ~20 s", "reste ~3 min", "reste ~1 h 05". */
export function formatEta(seconds: number): string {
  const s = Math.max(0, Math.ceil(seconds));
  if (s < 60) return `reste ~${s} s`;
  const m = Math.round(s / 60);
  if (m < 60) return `reste ~${m} min`;
  return `reste ~${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")}`;
}

/** "1,2 Go / 2,8 Go · 85,0 Mo/s · reste ~20 s" -- debit et temps restant
 * omis tant que le serveur ne les connait pas (debut de copie, lien dur). */
export function formatTransfer(transfer: TransferInfo): string {
  const parts = [`${formatBytes(transfer.bytes_done)} / ${formatBytes(transfer.bytes_total)}`];
  if (transfer.rate_bps !== null) parts.push(`${formatBytes(transfer.rate_bps)}/s`);
  if (transfer.eta_seconds !== null) parts.push(formatEta(transfer.eta_seconds));
  return parts.join(" · ");
}
