import { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import type { TimelineToolItem, TimelineTurn } from '../types';
import { MarkdownView } from './MarkdownView';

interface TimelineFeedProps {
  turns: TimelineTurn[];
}

function ToolRow({ item }: { item: TimelineToolItem }) {
  const [open, setOpen] = useState(false);
  const ok = item.status === 'ok' || item.status === 'completed';
  const hasDetail = Boolean(item.error || item.summary);

  return (
    <div className="text-[12.5px]">
      <button
        type="button"
        onClick={() => hasDetail && setOpen((v) => !v)}
        className={`group flex w-full items-center gap-2 py-1 text-left transition-colors ${
          hasDetail ? 'cursor-pointer hover:text-zinc-200' : 'cursor-default'
        }`}
        style={{ color: ok ? 'var(--text-muted)' : '#fb7185' }}
      >
        <span
          className={`h-1.5 w-1.5 shrink-0 rounded-full ${
            ok ? 'bg-emerald-500/70' : 'bg-rose-400'
          }`}
        />
        <span className="truncate">{item.label}</span>
        {item.duration_sec != null && (
          <span className="shrink-0 font-mono text-[11px] opacity-70">{item.duration_sec}s</span>
        )}
        {!ok && item.error && !open && (
          <span className="truncate text-[11.5px] text-rose-400/80">· {item.error}</span>
        )}
        {hasDetail && (
          <span className="ml-auto shrink-0 opacity-50 group-hover:opacity-100">
            {open ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
          </span>
        )}
      </button>
      {open && hasDetail && (
        <div
          className="ml-3.5 mt-1 mb-2 border-l pl-3 text-[12px] leading-relaxed"
          style={{ borderColor: 'var(--border-subtle)', color: 'var(--text-secondary)' }}
        >
          {item.summary && <div className="whitespace-pre-wrap">{item.summary}</div>}
          {item.error && <div className="mt-1 font-mono text-rose-400">{item.error}</div>}
        </div>
      )}
    </div>
  );
}

export function TimelineFeed({ turns }: TimelineFeedProps) {
  if (!turns.length) return null;

  return (
    <div className="space-y-3.5 px-1">
      {turns.map((turn) => (
        <div key={turn.turn} className="space-y-1.5">
          {turn.reply && (
            <div className="text-[14px] leading-relaxed">
              <MarkdownView content={turn.reply} />
            </div>
          )}
          {turn.tools.length > 0 && (
            <div className="pl-0.5">
              {turn.tools.map((tool, idx) => (
                <ToolRow key={`${turn.turn}-${idx}`} item={tool} />
              ))}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
