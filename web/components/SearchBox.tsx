"use client";

import { useRouter } from "next/navigation";
import { FormEvent, useEffect, useId, useRef, useState } from "react";
import { api } from "@/lib/api";
import { fmtAge } from "@/lib/format";
import type { SearchResponse } from "@/lib/types";
import { LabelChip, StatusBadge } from "./Chips";

/** Search by vessel name, IMO or MMSI with debounced suggestions (FR-001..FR-005). */
export function SearchBox({ autoFocus = false }: { autoFocus?: boolean }) {
  const router = useRouter();
  const listId = useId();
  const [q, setQ] = useState("");
  const [res, setRes] = useState<SearchResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [active, setActive] = useState(-1);
  const wrap = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const term = q.trim();
    if (term.length < 2) {
      setRes(null); setError(null); setBusy(false);
      return;
    }
    const ctrl = new AbortController();
    setBusy(true);
    const t = setTimeout(async () => {
      try {
        const r = await api.search(term, ctrl.signal);
        setRes(r); setError(null); setActive(-1); setOpen(true);
      } catch (e) {
        if ((e as Error).name !== "AbortError") { setError((e as Error).message); setRes(null); setOpen(true); }
      } finally {
        if (!ctrl.signal.aborted) setBusy(false);
      }
    }, 350); // debounce: do not send every keystroke (protects paid provider credits, NFR-007)
    return () => { clearTimeout(t); ctrl.abort(); };
  }, [q]);

  useEffect(() => {
    const onDown = (e: MouseEvent) => { if (!wrap.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, []);

  // Tracked ships come first, then ships known only from a berthing schedule; keyboard navigation covers both.
  const total = res ? res.count + res.scheduled.length : 0;
  const go = (idx: number) => {
    const v = res?.results[idx];
    if (v) { setOpen(false); router.push(`/vessel/${v.imo ?? v.mmsi}`); }
    else if (idx < total) { setOpen(false); router.push("/schedule"); }
  };

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (total > 0) go(active >= 0 ? active : 0);
  };

  const onKey = (e: React.KeyboardEvent) => {
    if (total === 0) return;
    if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); setActive((a) => (a + 1) % total); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setActive((a) => (a <= 0 ? total - 1 : a - 1)); }
    else if (e.key === "Escape") setOpen(false);
  };

  return (
    <div className="search" ref={wrap}>
      <form onSubmit={onSubmit} role="search" aria-label="Search vessels">
        <label htmlFor="vessel-search" className="sr-only">Search by vessel name, IMO number or MMSI</label>
        <input
          id="vessel-search" type="search" value={q} autoFocus={autoFocus} autoComplete="off" spellCheck={false}
          maxLength={40} placeholder="Search vessel name, IMO or MMSI…" role="combobox" aria-expanded={open}
          aria-controls={listId} aria-autocomplete="list" aria-activedescendant={active >= 0 ? `${listId}-${active}` : undefined}
          onChange={(e) => setQ(e.target.value)} onFocus={() => res && setOpen(true)} onKeyDown={onKey}
        />
        <button type="submit" disabled={total === 0}>Track</button>
      </form>
      <p className="sr-only" role="status" aria-live="polite">
        {busy ? "Searching" : res ? `${total} result${total === 1 ? "" : "s"}` : ""}
      </p>
      {open && (res || error) && (
        <ul className="suggest" id={listId} role="listbox" aria-label="Search results">
          {error && <li className="note" role="option" aria-selected="false">{error}</li>}
          {res && total === 0 && <li className="note" role="option" aria-selected="false">{res.note ?? "No matches."}</li>}
          {res?.results.map((v, i) => (
            <li key={v.mmsi} id={`${listId}-${i}`} role="option" aria-selected={i === active}
                onMouseEnter={() => setActive(i)} onClick={() => go(i)}>
              <strong>{v.name}</strong>
              <div className="muted small">
                {v.category_label} · {v.imo ? `IMO ${v.imo} · ` : ""}MMSI {v.mmsi}
                {v.position ? ` · seen ${fmtAge(v.position.age_minutes)}${v.position.stale ? " (stale)" : ""}` : " · no position yet"}
                {" · "}<StatusBadge status={v.call_status} label={v.call_status ?? (v.colombo_bound ? "Colombo-bound" : v.lk_port ? `Bound for ${v.lk_port}` : "Not calling Colombo")} />
              </div>
            </li>
          ))}
          {res?.scheduled.map((s, j) => {
            const i = res.count + j;
            return (
              <li key={`sheet-${s.name}`} id={`${listId}-${i}`} role="option" aria-selected={i === active}
                  onMouseEnter={() => setActive(i)} onClick={() => go(i)}>
                <strong>{s.name}</strong>
                <div className="muted small">
                  On a berthing schedule · no live position{s.terminal_name ? ` · ${s.terminal_name}` : ""}
                  {s.berth_code ? ` · berth ${s.berth_code}` : ""} <LabelChip label={s.label} />
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
