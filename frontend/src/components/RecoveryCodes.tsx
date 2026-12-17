import { useState } from "react";
import Button from "./Button";

/** Liste des codes de secours + Copier / Telecharger .txt (partage entre
 * l'ecran de connexion et les Reglages). */
export default function RecoveryCodes({ codes }: { codes: string[] }) {
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function copyCodes() {
    try {
      await navigator.clipboard.writeText(codes.join("\n"));
      setCopied(true);
      setError(null);
    } catch {
      setError("Copie impossible : utilisez le téléchargement.");
    }
  }

  function downloadCodes() {
    const url = URL.createObjectURL(new Blob([codes.join("\n") + "\n"], { type: "text/plain" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = "nfogen-codes-de-secours.txt";
    a.click();
    URL.revokeObjectURL(url);
  }

  return (
    <div>
      <ul className="mb-2.5 grid grid-cols-2 gap-1.5 rounded-md bg-surface-2 p-2.5 font-mono text-[13px]">
        {codes.map((c) => (
          <li key={c}>{c}</li>
        ))}
      </ul>
      <div className="flex gap-2">
        <Button size="sm" onClick={() => void copyCodes()}>{copied ? "Copié" : "Copier"}</Button>
        <Button size="sm" onClick={downloadCodes}>Télécharger .txt</Button>
      </div>
      {error && (
        <p role="alert" className="mt-3 rounded-md bg-crit-bg px-2.5 py-2 text-[13px] text-crit">
          {error}
        </p>
      )}
    </div>
  );
}
