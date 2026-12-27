"use client";

import Link from "next/link";
import { PageHeading } from "@/components/Workspace";
import { useState } from "react";
import { ConsoleIcon } from "@/components/ConsoleIcon";

import { CandidateList } from "@/components/CandidateList";
import { CandidateDetail } from "@/components/CandidateDetail";
import { InvestigationPanel } from "@/components/InvestigationPanel";
import { Panel, EmptyState } from "@/components/ui/primitives";
import type { CandidateEvent, InvestigationResult, PageParams } from "@/lib/api/types";

/**
 * The investigate console: the core page.
 *
 * Left: the candidate list (paginated, filterable). Right: the selected
 * candidate's detail + evidence, then the Agent investigation. Selecting shows
 * evidence immediately (no LLM wait); investigating is an explicit long task.
 *
 * Deep-linkable via ?candidate=<id> so a URL can be shared or refreshed.
 */
export default function InvestigatePage() {
  const [page, setPage] = useState<PageParams>({ limit: 20, offset: 0 });
  const [selected, setSelected] = useState<CandidateEvent | null>(null);
  const [result, setResult] = useState<InvestigationResult | null>(null);

  // Read the deep-link param without useSearchParams so the page stays a plain
  // client component (and doesn't force a Suspense boundary at build time).
  const [deepLink] = useState<string | null>(() => {
    if (typeof window === "undefined") return null;
    return new URLSearchParams(window.location.search).get("candidate");
  });

  const activeId = selected?.candidate_id ?? deepLink;

  function select(c: CandidateEvent) {
    setSelected(c);
    const url = new URL(window.location.href);
    url.searchParams.set("candidate", c.candidate_id);
    window.history.replaceState(null, "", url);
  }

  return (
    <div className="stagger space-y-4">
      <PageHeading icon="search" title="调查台" hint="选择候选异常，核对遥测证据后再发起调查">
        <Link href="/alerts"><ConsoleIcon name="alert" />查看告警</Link>
      </PageHeading>

      <div className="dd-investigate grid grid-cols-1 items-start gap-4 lg:grid-cols-[minmax(320px,34%)_minmax(0,1fr)]">
        <CandidateList
          page={page}
          onPage={setPage}
          selectedId={activeId}
          onSelect={select}
          filters={{}}
        />

        <div className="min-w-0 space-y-4">
          {!activeId ? (
            <section className="dd-card dd-investigate-guide">
              <span className="dd-guide-icon" aria-hidden="true" />
              <h2>选择一条候选异常</h2>
              <p>查看设备、部件和异常发生时的遥测数据。</p>
              <div>
                <span><ConsoleIcon name="monitor"/>核对证据</span>
                <ConsoleIcon name="next" size={15}/>
                <span><ConsoleIcon name="search"/>发起调查</span>
                <ConsoleIcon name="next" size={15}/>
                <span><ConsoleIcon name="archive"/>审阅报告</span>
              </div>
            </section>
          ) : (
            <>
              <CandidateDetail candidateId={activeId} selected={selected ?? undefined} />
              {selected ? (
                <InvestigationPanel
                  candidate={selected}
                  existingResult={result}
                  onResult={setResult}
                />
              ) : (
                <Panel title="Agent 调查">
                  <EmptyState
                    title="候选来自深链，尚未加载完整信息"
                    hint="请从左侧列表点选该候选后再发起调查。"
                  />
                </Panel>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
