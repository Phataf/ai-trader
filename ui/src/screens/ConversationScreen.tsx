import { getRouteApi, Link } from "@tanstack/react-router";
import { ArrowUpRight, Bot, FileSignature, Plus, SendHorizontal, UserRound } from "lucide-react";
import { useMemo } from "react";
import { Button } from "react-aria-components";
import { OriginBadge, Tag, TraderTag, UntrustedTag } from "@/components/Badges";
import { ControlChain } from "@/components/ControlChain";
import { EvidenceValue, Time } from "@/components/Figures";
import { EmptyState, Loaded, PageHeader, Panel, Skeleton } from "@/components/Panel";
import { useDecision, useThreads } from "@/data/hooks";
import type { ChatBlock, ChatMessageView, ChatThread, EvidenceItem } from "@/domain/types";
import { useI18n } from "@/i18n";
import c from "./conversation.module.css";
import s from "./screens.module.css";

const routeApi = getRouteApi("/conversation");

function EvidenceList({ items }: { items: EvidenceItem[] }) {
  return (
    <ul className={s.evidence}>
      {items.map((e) => (
        <li key={e.label} className={s.evidenceItem}>
          <span>{e.label}</span>
          <EvidenceValue value={e.value} className={s.evidenceValue} />
          <span className={s.evidenceMeta}>
            {e.source}
            <OriginBadge origin={e.data_origin} />
            {e.untrusted ? <UntrustedTag /> : null}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** A decision cited by the agent, read from the same source as the Décisions screen. */
function DecisionCard({ id }: { id: string }) {
  const { m } = useI18n();
  const query = useDecision(id);
  if (query.isPending) return <Skeleton rows={2} />;
  const detail = query.data?.data;
  if (!query.data || !detail) return <p className={s.note}>Décision {id} introuvable.</p>;
  return (
    <div className={c.card}>
      <div className={c.cardHead}>
        <span className={c.cardKind}>{m.conversation.linkedDecision}</span>
        <span className="mono">{detail.decision_id}</span>
        <OriginBadge origin={query.data.data_origin} />
      </div>
      <div className={c.cardLine}>
        <TraderTag trader={detail.trader} />
        <strong>{detail.symbol}</strong>
        {detail.side ? <span className={s.sub}>{m.common.side[detail.side]}</span> : null}
        <Tag tone={detail.outcome === "EXECUTED" ? "good" : "muted"}>
          {m.decisions.outcomes[detail.outcome]}
        </Tag>
      </div>
      <p className={c.cardText}>{detail.headline}</p>
      <div className={c.cardLine}>
        <ControlChain chain={detail.chain} compact />
        <Link to="/decisions" search={{ id: detail.decision_id }} className={s.linkButton}>
          Ouvrir la justification
          <ArrowUpRight size={14} aria-hidden="true" />
        </Link>
      </div>
    </div>
  );
}

function DraftCard({ block }: { block: Extract<ChatBlock, { type: "draft" }> }) {
  const { m } = useI18n();
  return (
    <div className={c.card} data-kind="draft">
      <div className={c.cardHead}>
        <FileSignature size={15} aria-hidden="true" />
        <span className={c.cardKind}>{m.conversation.draft}</span>
        <Tag tone="warning">{m.conversation.draftUnsigned}</Tag>
      </div>
      <strong>{block.title}</strong>
      <table className={s.metricTable}>
        <caption className="visually-hidden">{block.title}</caption>
        <thead>
          <tr>
            <th scope="col">{m.conversation.field}</th>
            <th scope="col">{m.conversation.current}</th>
            <th scope="col">{m.conversation.proposed}</th>
          </tr>
        </thead>
        <tbody>
          {block.changes.map((change) => (
            <tr key={change.field}>
              <th scope="row">{change.field}</th>
              <td>{change.current}</td>
              <td>
                <strong>{change.proposed}</strong>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className={c.cardText}>{block.rationale}</p>
      <p className={s.note}>
        Ce brouillon ne s'applique pas depuis la conversation.{" "}
        <Link to="/mandates" className={c.inlineLink}>
          Le retrouver dans Mandats et autorisations
        </Link>
        .
      </p>
    </div>
  );
}

function Block({ block }: { block: ChatBlock }) {
  switch (block.type) {
    case "text":
      return <p className={c.text}>{block.text}</p>;
    case "evidence":
      return <EvidenceList items={block.items} />;
    case "decision":
      return <DecisionCard id={block.decision_id} />;
    case "metrics":
      return (
        <dl className={c.metrics}>
          {block.rows.map((row) => (
            <div key={row.label} className={c.metric}>
              <dt>{row.label}</dt>
              <dd className={row.tone ? `num ${row.tone}` : "num"}>{row.value}</dd>
            </div>
          ))}
        </dl>
      );
    case "draft":
      return <DraftCard block={block} />;
  }
}

function Message({ message }: { message: ChatMessageView }) {
  const { m } = useI18n();
  const isAgent = message.role === "agent";
  return (
    <li className={c.message} data-role={message.role}>
      <div className={c.author}>
        {isAgent ? <Bot size={15} aria-hidden="true" /> : <UserRound size={15} aria-hidden="true" />}
        <span>{isAgent ? m.conversation.agent : m.conversation.owner}</span>
        <span className={c.when}>
          <Time at={message.at} date={false} />
        </span>
      </div>
      <div className={c.body}>
        {message.blocks.map((block, i) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: blocks have no identity of their own, order is stable
          <Block key={i} block={block} />
        ))}
      </div>
    </li>
  );
}

function Composer() {
  const { m } = useI18n();
  return (
    <div className={c.composer}>
      <label className="visually-hidden" htmlFor="composer">
        {m.conversation.composer}
      </label>
      <textarea
        id="composer"
        className={c.input}
        rows={2}
        placeholder={m.conversation.composer}
        disabled
        aria-describedby="composer-note"
      />
      <Button className={c.send} isDisabled aria-label={m.conversation.send}>
        <SendHorizontal size={16} aria-hidden="true" />
      </Button>
      <p id="composer-note" className={c.composerNote}>
        {m.conversation.disabled}
      </p>
    </div>
  );
}

/** Decisions, evidence and drafts cited anywhere in the thread, gathered for the side panel. */
function useThreadContext(thread: ChatThread | undefined) {
  return useMemo(() => {
    const decisions: string[] = [];
    const evidence: EvidenceItem[] = [];
    const drafts: string[] = [];
    for (const message of thread?.messages ?? []) {
      for (const block of message.blocks) {
        if (block.type === "decision" && !decisions.includes(block.decision_id))
          decisions.push(block.decision_id);
        if (block.type === "evidence") evidence.push(...block.items);
        if (block.type === "draft") drafts.push(block.title);
      }
    }
    return { decisions, evidence, drafts };
  }, [thread]);
}

function Workspace({
  threads,
  origin,
  asOf,
}: {
  threads: ChatThread[];
  origin: Parameters<typeof OriginBadge>[0]["origin"];
  asOf: string;
}) {
  const { m } = useI18n();
  const search = routeApi.useSearch();
  const navigate = routeApi.useNavigate();
  const thread = threads.find((t) => t.id === search.thread) ?? threads[0];
  const context = useThreadContext(thread);

  return (
    <div className={c.workspace}>
      <nav className={c.threads} aria-label={m.conversation.threads}>
        <div className={c.paneHead}>
          <h2 className={c.paneTitle}>{m.conversation.threads}</h2>
          <Button
            className={c.iconButton}
            isDisabled
            aria-label={`${m.conversation.newThread} (${m.common.unavailableUntil("4.6")})`}
          >
            <Plus size={15} aria-hidden="true" />
          </Button>
        </div>
        <label className={c.threadSelect}>
          <span className="visually-hidden">{m.conversation.threads}</span>
          <select
            className={s.select}
            value={thread?.id ?? ""}
            onChange={(e) => void navigate({ search: { thread: e.target.value } })}
          >
            {threads.map((t) => (
              <option key={t.id} value={t.id}>
                {t.title}
              </option>
            ))}
          </select>
        </label>
        <ul className={c.threadList}>
          {threads.map((t) => (
            <li key={t.id}>
              <Link
                to="/conversation"
                search={{ thread: t.id }}
                className={c.thread}
                aria-current={t.id === thread?.id ? "page" : undefined}
                data-selected={t.id === thread?.id || undefined}
              >
                <span className={c.threadTitle}>{t.title}</span>
                <span className={c.when}>
                  <Time at={t.updated_at} /> · {t.messages.length} messages
                </span>
              </Link>
            </li>
          ))}
        </ul>
      </nav>

      <section className={c.transcript} aria-labelledby="thread-title">
        <div className={c.paneHead}>
          <h2 className={c.paneTitle} id="thread-title">
            {thread?.title ?? m.conversation.title}
          </h2>
          <span className={c.paneMeta}>
            <Time at={asOf} />
            <OriginBadge origin={origin} />
          </span>
        </div>
        {thread && thread.messages.length > 0 ? (
          <ol className={c.messages}>
            {thread.messages.map((message) => (
              <Message key={message.id} message={message} />
            ))}
          </ol>
        ) : (
          <EmptyState title="Ce fil ne contient aucun message dans la maquette.">
            Les fils réels s'afficheront ici quand la conversation ouvrira au jalon 4.6.
          </EmptyState>
        )}
        <Composer />
      </section>

      <aside className={c.context} aria-labelledby="context-title">
        <div className={c.paneHead}>
          <h2 className={c.paneTitle} id="context-title">
            {m.conversation.context}
          </h2>
        </div>
        {context.decisions.length + context.evidence.length + context.drafts.length === 0 ? (
          <EmptyState title={m.conversation.noContext} />
        ) : (
          <>
            {context.decisions.length > 0 ? (
              <div className={s.section}>
                <h3 className={s.sectionTitle}>Décisions citées</h3>
                {context.decisions.map((id) => (
                  <Link key={id} to="/decisions" search={{ id }} className={c.contextLink}>
                    <span className="mono">{id}</span>
                    <ArrowUpRight size={14} aria-hidden="true" />
                  </Link>
                ))}
              </div>
            ) : null}
            {context.evidence.length > 0 ? (
              <div className={s.section}>
                <h3 className={s.sectionTitle}>Sources citées</h3>
                <ul className={c.sources}>
                  {[...new Map(context.evidence.map((e) => [e.source, e])).values()].map((e) => (
                    <li key={e.source}>
                      <span>{e.source}</span>
                      <OriginBadge origin={e.data_origin} />
                      {e.untrusted ? <UntrustedTag /> : null}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}
            {context.drafts.length > 0 ? (
              <div className={s.section}>
                <h3 className={s.sectionTitle}>Brouillons proposés</h3>
                {context.drafts.map((title) => (
                  <p key={title} className={c.contextDraft}>
                    <FileSignature size={14} aria-hidden="true" />
                    {title}
                  </p>
                ))}
                <p className={s.note}>Non signés. Aucun changement de mandat ne part de la conversation.</p>
              </div>
            ) : null}
          </>
        )}
      </aside>
    </div>
  );
}

export function ConversationScreen() {
  const { m } = useI18n();
  const threads = useThreads();
  return (
    <>
      <PageHeader title={m.conversation.title} />
      <Loaded query={threads} rows={10}>
        {(items, meta) =>
          items.length === 0 ? (
            <Panel title={m.conversation.threads}>
              <EmptyState title="Aucun fil de conversation." />
            </Panel>
          ) : (
            <Workspace threads={items} origin={meta.data_origin} asOf={meta.as_of} />
          )
        }
      </Loaded>
    </>
  );
}
