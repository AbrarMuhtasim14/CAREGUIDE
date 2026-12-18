"use client";

import { useEffect, useState } from "react";
import { FileText, ShieldAlert, Building2, RefreshCw } from "lucide-react";
import {
  AuditLogEntry,
  VendorContractItem,
  formatCents,
  listAuditLogs,
  listVendors,
} from "@/lib/api";

export default function VendorsAndAuditPage() {
  const [vendors, setVendors] = useState<VendorContractItem[]>([]);
  const [logs, setLogs] = useState<AuditLogEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  async function refresh() {
    setLoading(true);
    setError(null);
    try {
      const [v, l] = await Promise.all([listVendors(), listAuditLogs()]);
      setVendors(v);
      setLogs(l);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load data");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refresh();
  }, []);

  return (
    <div className="space-y-8">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">
            Vendor Master, MSA Clauses &amp; Immutable Audit Ledger
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            Live Postgres records governing cumulative YTD rebate tiers, surcharge bans, and SHA-256 event proofs.
          </p>
        </div>
        <button
          onClick={() => void refresh()}
          className="inline-flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 shadow-sm hover:bg-slate-50"
        >
          <RefreshCw className="h-4 w-4" />
          Refresh Neon Data
        </button>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {error}
        </div>
      )}

      <section className="space-y-4">
        <h2 className="flex items-center gap-2 text-lg font-semibold text-slate-900">
          <Building2 className="h-5 w-5 text-slate-600" />
          Vendors &amp; Master Services Agreements
        </h2>

        {loading ? (
          <div className="rounded-xl border border-slate-200 bg-white p-6 text-sm text-slate-500">
            Loading vendor contracts from Neon...
          </div>
        ) : (
          <div className="grid gap-4 md:grid-cols-2">
            {vendors.map((v) => (
              <div
                key={v.id}
                className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm"
              >
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-xs font-semibold text-slate-500">
                        {v.vendor_code}
                      </span>
                      <span
                        className={`rounded-full px-2 py-0.5 text-xs font-medium ${
                          v.status === "active"
                            ? "bg-emerald-100 text-emerald-800"
                            : "bg-rose-100 text-rose-800"
                        }`}
                      >
                        {v.status}
                      </span>
                    </div>
                    <h3 className="mt-1 text-base font-semibold text-slate-900">
                      {v.name}
                    </h3>
                    <p className="text-xs text-slate-500">
                      Tax ID: {v.tax_id} · Terms: {v.payment_terms}
                    </p>
                  </div>
                  <div className="text-right">
                    <div className="text-xs uppercase tracking-wider text-slate-500">
                      YTD Spend
                    </div>
                    <div className="font-mono text-lg font-bold tabular-nums text-slate-900">
                      {formatCents(v.ytd_spend_cents)}
                    </div>
                  </div>
                </div>

                <div className="mt-4 space-y-3 border-t border-slate-100 pt-4">
                  {v.contracts.map((c) => {
                    const expired = new Date(c.effective_to) < new Date("2026-01-01");
                    return (
                      <div
                        key={c.id}
                        className="rounded-lg bg-slate-50 p-3 text-xs text-slate-700"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="flex items-center gap-1.5 font-mono font-semibold text-slate-900">
                            <FileText className="h-3.5 w-3.5 text-slate-500" />
                            {c.contract_number}
                          </span>
                          <span
                            className={`rounded px-1.5 py-0.5 font-medium ${
                              expired
                                ? "bg-rose-100 text-rose-700"
                                : "bg-emerald-100 text-emerald-700"
                            }`}
                          >
                            {c.effective_from} → {c.effective_to}
                          </span>
                        </div>
                        <div className="mt-2 grid gap-1 text-slate-600">
                          <div>
                            Early-pay discount:{" "}
                            <span className="font-mono font-medium text-slate-900">
                              {(c.early_pay_discount_bps / 100).toFixed(2)}%
                            </span>{" "}
                            within {c.early_pay_days} days
                          </div>
                          <div>
                            Volume rebate tiers:{" "}
                            {c.discount_tiers_json.length === 0 ? (
                              <span className="text-slate-400">None</span>
                            ) : (
                              c.discount_tiers_json.map((t, idx) => (
                                <span
                                  key={idx}
                                  className="mr-1.5 inline-block rounded bg-blue-50 px-1.5 py-0.5 font-mono text-[11px] text-blue-800"
                                >
                                  ≥{formatCents(Number(t.min_ytd_cents || 0))} →{" "}
                                  {(Number(t.rebate_bps || 0) / 100).toFixed(1)}%
                                </span>
                              ))
                            )}
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      <section className="space-y-4">
        <h2 className="flex items-center gap-2 text-lg font-semibold text-slate-900">
          <ShieldAlert className="h-5 w-5 text-slate-600" />
          Audit Trail (Append-Only Neon Ledger)
        </h2>
        <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
              <thead className="bg-slate-50 text-slate-600">
                <tr>
                  <th className="px-4 py-3 font-semibold">Timestamp</th>
                  <th className="px-4 py-3 font-semibold">Actor</th>
                  <th className="px-4 py-3 font-semibold">Action</th>
                  <th className="px-4 py-3 font-semibold">Flow ID</th>
                  <th className="px-4 py-3 font-semibold">Payload SHA-256</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {logs.length === 0 ? (
                  <tr>
                    <td
                      colSpan={5}
                      className="px-4 py-6 text-center text-slate-500"
                    >
                      No audit events logged yet.
                    </td>
                  </tr>
                ) : (
                  logs.map((entry) => (
                    <tr key={entry.id} className="hover:bg-slate-50/75">
                      <td className="whitespace-nowrap px-4 py-2.5 font-mono text-slate-600">
                        {new Date(entry.created_at).toLocaleString()}
                      </td>
                      <td className="px-4 py-2.5 font-medium text-slate-900">
                        {entry.actor}
                      </td>
                      <td className="px-4 py-2.5">
                        <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-slate-800">
                          {entry.action}
                        </span>
                      </td>
                      <td className="px-4 py-2.5 font-mono text-slate-500">
                        {entry.flow_id.slice(0, 14)}…
                      </td>
                      <td className="px-4 py-2.5 font-mono text-slate-400">
                        {entry.payload_sha256.slice(0, 18)}…
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      </section>
    </div>
  );
}
