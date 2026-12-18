import type { Metadata } from "next";
import Link from "next/link";
import { ShieldCheck } from "lucide-react";
import "./globals.css";

export const metadata: Metadata = {
  title: "CareGuide DocIntel | AI Document Intelligence & P2P Workbench",
  description:
    "Multimodal Document Intelligence, Cross-Verification, pgvector Semantic Search, and CrewAI P2P Compliance on Neon Postgres.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-slate-50 text-slate-900 antialiased">
        <header className="border-b border-slate-800 bg-slate-950 text-white">
          <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3.5 sm:px-6 lg:px-8">
            <div className="flex items-center gap-3">
              <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-emerald-500/15 ring-1 ring-emerald-400/40">
                <ShieldCheck className="h-5 w-5 text-emerald-400" />
              </div>
              <div>
                <div className="flex items-center gap-2">
                  <span className="text-sm font-semibold tracking-tight text-white">
                    CareGuide DocIntel
                  </span>
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[11px] text-emerald-300">
                    SubQ Vision · pgvector · Neon
                  </span>
                </div>
                <p className="text-xs text-slate-400">
                  Multi-Format Ingestion, Validation, Cross-Verification &amp; RAG Search
                </p>
              </div>
            </div>

            <nav className="flex flex-wrap items-center gap-1 sm:gap-2">
              <Link
                href="/"
                className="rounded-md px-3 py-1.5 text-sm font-medium text-slate-200 transition hover:bg-slate-800 hover:text-white"
              >
                Document Workbench
              </Link>
              <Link
                href="/cross-verify"
                className="rounded-md px-3 py-1.5 text-sm font-medium text-slate-200 transition hover:bg-slate-800 hover:text-white"
              >
                Cross-Verify
              </Link>
              <Link
                href="/p2p"
                className="rounded-md px-3 py-1.5 text-sm font-medium text-slate-200 transition hover:bg-slate-800 hover:text-white"
              >
                P2P Flow
              </Link>
              <Link
                href="/approvals"
                className="rounded-md px-3 py-1.5 text-sm font-medium text-slate-200 transition hover:bg-slate-800 hover:text-white"
              >
                Approvals
              </Link>
              <Link
                href="/vendors"
                className="rounded-md px-3 py-1.5 text-sm font-medium text-slate-200 transition hover:bg-slate-800 hover:text-white"
              >
                Contracts &amp; Audit
              </Link>
            </nav>
          </div>
        </header>

        <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6 lg:px-8">
          {children}
        </main>
      </body>
    </html>
  );
}
