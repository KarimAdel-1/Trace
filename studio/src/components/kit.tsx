/* Building blocks of the Studio's look: side tree, project card, board columns, tags and avatars. */
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { ChevronDown, ChevronRight, ChevronsLeft, Plus, Search } from 'lucide-react';
import { createPortal } from 'react-dom';
import { useApp } from '../lib/appContext';

export type Tone = 'green' | 'red' | 'amber' | 'blue' | 'grey';

export function Tag({ tone = 'grey', children, tip }: { tone?: Tone; children: ReactNode; tip?: string }) {
  return <span className={`tag tag-${tone}`} data-tip={tip}>{children}</span>;
}

export function Level({ tone, children }: { tone: Tone; children: ReactNode }) {
  return <span className={`level level-${tone}`}><i aria-hidden />{children}</span>;
}

// ------------------------------------------------------------------ title with its sub-pages

export interface SubPage { key: string; label: string; tip?: string; count?: number }

/** Page name in the top bar, with the page's parts as a row of diamonds beneath it. */
export function PageTitle({ title, icon, nav, value, onNav }: {
  title: ReactNode; icon?: ReactNode; nav?: SubPage[]; value?: string; onNav?: (key: string) => void;
}) {
  const { slots } = useApp();
  const row = useRef<HTMLDivElement>(null);
  // On a phone the parts scroll sideways: keep the open one in view.
  useEffect(() => {
    const on = row.current?.querySelector<HTMLElement>("[aria-selected='true']");
    if (on && row.current) row.current.scrollLeft = on.offsetLeft - (row.current.clientWidth - on.offsetWidth) / 2;
  }, [value, slots.title]);
  if (!slots.title) return null;
  return createPortal(
    <div className={`title${nav?.length ? ' has-nav' : ''}`}>
      <div className="title-row">
        {nav && <i className="title-ring" aria-hidden />}
        <h1>{title}</h1>
        {icon}
      </div>
      {nav && nav.length > 0 && (
        <div className="subnav" ref={row} role="tablist" aria-label="Parts of this page" onKeyDown={(e) => {
          const d = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0;
          if (!d) return;
          e.preventDefault();
          const i = (nav.findIndex((n) => n.key === value) + d + nav.length) % nav.length;
          onNav?.(nav[i].key);
          e.currentTarget.querySelectorAll('button')[i]?.focus();
        }}>
          {nav.map((n) => (
            <button key={n.key} type="button" role="tab" aria-selected={n.key === value} tabIndex={n.key === value ? 0 : -1}
              onClick={() => onNav?.(n.key)} data-tip={n.tip}>
              <i className="diamond" aria-hidden />{n.label}{n.count ? <b>{n.count}</b> : null}
            </button>
          ))}
        </div>
      )}
    </div>, slots.title);
}

// ------------------------------------------------------------------ side tree

export interface TreeLeaf { key: string; label: ReactNode; href: string; current?: boolean; tone?: Tone; tip?: string }
export interface TreeNode extends Omit<TreeLeaf, 'href'> { href?: string; end?: ReactNode; children?: TreeLeaf[] }
export interface TreeGroup { title: string; nodes: TreeNode[] }

export function SideTree({ groups, query, onQuery, placeholder, action, empty, openFirst }: {
  groups: TreeGroup[]; query: string; onQuery: (q: string) => void; placeholder: string; empty?: ReactNode;
  /** with nothing selected, open the first node so the list shows what is inside */
  openFirst?: boolean;
  action?: { label: string; href?: string; onClick?: () => void };
}) {
  const { slots, hidePanel } = useApp();
  if (!slots.panel) return null;
  const shown = groups.filter((g) => g.nodes.length);
  const anyCurrent = groups.some((g) => g.nodes.some((n) => n.current || n.children?.some((c) => c.current)));
  return createPortal(
    <>
      <div className="side-search">
        <Search size={19} aria-hidden />
        <input placeholder={placeholder} aria-label={placeholder} value={query} onChange={(e) => onQuery(e.target.value)} />
        <button type="button" onClick={hidePanel} aria-label="Hide this list" data-tip="Hide this list"><ChevronsLeft size={18} /></button>
      </div>
      <div className="side-scroll">
        {shown.map((g, i) => <Group key={g.title} group={g} force={query !== ''} openFirst={openFirst && i === 0 && !anyCurrent} />)}
        {!shown.length && <p className="side-empty">{query ? 'Nothing matches.' : empty}</p>}
      </div>
      {action && (
        <div className="side-foot">
          {action.href ? <a className="btn btn-primary btn-wide" href={action.href}>{action.label}</a>
            : <button className="btn btn-primary btn-wide" onClick={action.onClick}>{action.label}</button>}
        </div>
      )}
    </>, slots.panel);
}

function Group({ group, force, openFirst }: { group: TreeGroup; force: boolean; openFirst?: boolean }) {
  const [open, setOpen] = useState(true);
  return (
    <section className="tree-group">
      <button type="button" className="tree-title" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        {open || force ? <ChevronDown size={15} aria-hidden /> : <ChevronRight size={15} aria-hidden />}{group.title}
      </button>
      {(open || force) && group.nodes.map((n, i) => <Node key={n.key} node={n} start={force || (openFirst && i === 0)} />)}
    </section>
  );
}

function Node({ node, start }: { node: TreeNode; start?: boolean }) {
  const within = Boolean(node.children?.some((c) => c.current));
  const [toggled, setToggled] = useState<boolean | null>(null);
  const open = toggled ?? (within || Boolean(start));
  const on = node.current || within;
  const body = <><i className={`ring ring-${node.tone ?? 'grey'}${on ? ' on' : ''}`} aria-hidden /><span className="ellipsis">{node.label}</span>{node.end && <span className="tree-end">{node.end}</span>}</>;
  return (
    <div className={`tree-node${open && node.children?.length ? ' open' : ''}`}>
      {node.href
        ? <a className="tree-item" href={node.href} aria-current={node.current ? 'page' : undefined} data-tip={node.tip}>{body}</a>
        : <button type="button" className="tree-item" aria-expanded={open} onClick={() => setToggled(!open)} data-tip={node.tip}>{body}</button>}
      {open && node.children && node.children.length > 0 && (
        <div className="tree-kids">
          {node.children.map((c) => (
            <a key={c.key} href={c.href} aria-current={c.current ? 'page' : undefined} data-tip={c.tip}>
              <i className={`diamond diamond-${c.tone ?? 'grey'}`} aria-hidden /><span className="ellipsis">{c.label}</span>
            </a>
          ))}
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ project card, board, avatars

/** The summary card at the top of a page: what this is, its facts, and the one main action. */
export function HeadCard({ title, icon, children, facts, people, actions, tools, tone }: {
  title: ReactNode; icon?: ReactNode; children?: ReactNode; facts?: ReactNode; people?: string[]; actions?: ReactNode; tools?: ReactNode; tone?: 'good' | 'bad';
}) {
  return (
    <section className={`card head-card${tone ? ` ${tone}` : ''}`}>
      <div className="hc-top">
        <h2>{title}</h2>{icon}
        {tools && <div className="hc-tools">{tools}</div>}
      </div>
      {children && <div className="hc-text">{children}</div>}
      <div className="hc-foot">
        {facts && <div className="facts">{facts}</div>}
        <div className="hc-end">{people && people.length > 0 && <Avatars names={people} max={4} />}{actions}</div>
      </div>
    </section>
  );
}

export function Fact({ icon, children, tip }: { icon?: ReactNode; children: ReactNode; tip?: string }) {
  return <span className="fact" data-tip={tip}>{icon}{children}</span>;
}

export function Column({ title, count, action, tone, children }: {
  title: ReactNode; count?: ReactNode; action?: ReactNode; tone?: 'good' | 'bad'; children: ReactNode;
}) {
  return (
    <section className={`column${tone ? ` ${tone}` : ''}`} aria-label={typeof title === 'string' ? title : undefined}>
      <header><h3>{title}</h3>{count !== undefined && <span>{count}</span>}{action && <div>{action}</div>}</header>
      <div className="column-body">{children}</div>
    </section>
  );
}

export function PlusLink({ href, label }: { href: string; label: string }) {
  return <a className="round-btn" href={href} aria-label={label} data-tip={label}><Plus size={15} /></a>;
}

const HUES = [214, 28, 150, 330, 262, 46, 188, 4];

function hue(name: string): number {
  let h = 0;
  for (const c of name) h = (h * 31 + c.charCodeAt(0)) >>> 0;
  return HUES[h % HUES.length];
}

/** The programs that take part, as a stack of initials. Their names are in the tooltips. */
export function Avatars({ names, max = 3 }: { names: string[]; max?: number }) {
  if (!names.length) return null;
  const shown = names.slice(0, names.length > max + 1 ? max : max + 1);
  const rest = names.slice(shown.length);
  return (
    <span className="avatars" role="img" aria-label={`Programs: ${names.join(', ')}`}>
      {shown.map((n) => <i key={n} style={{ ['--h' as string]: hue(n) }} data-tip={n}>{n[0]?.toUpperCase()}</i>)}
      {rest.length > 0 && <i className="more" data-tip={rest.join(', ')}>+{rest.length}</i>}
    </span>
  );
}

export function SectionHead({ title, count, href, link }: { title: string; count?: ReactNode; href?: string; link?: string }) {
  return (
    <div className="section-head">
      <h2>{title}</h2>{count !== undefined && <span className="count">{count}</span>}
      {href && <a href={href}>{link} <ChevronRight size={15} aria-hidden /></a>}
    </div>
  );
}
