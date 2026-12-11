import { useEffect, useRef } from 'react';
import { Copy, ExternalLink, Eye, FolderOpen, Link2 } from 'lucide-react';
import { api } from '../api';

export interface FileContextTarget {
  mount: string;
  path: string;
  name: string;
  directory?: boolean;
}

export interface FileContextMenuState {
  x: number;
  y: number;
  target: FileContextTarget;
}

interface FileContextMenuProps {
  task: string;
  state: FileContextMenuState | null;
  onClose: () => void;
  onPreview?: (target: FileContextTarget) => void;
  onNotify?: (msg: string, tone?: 'info' | 'error') => void;
}

async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fallback below
  }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}

export function FileContextMenu({
  task,
  state,
  onClose,
  onPreview,
  onNotify,
}: FileContextMenuProps) {
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!state) return;
    const handlePointer = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) {
        onClose();
      }
    };
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    const handleScroll = () => onClose();
    window.addEventListener('mousedown', handlePointer, true);
    window.addEventListener('keydown', handleKey);
    window.addEventListener('scroll', handleScroll, true);
    return () => {
      window.removeEventListener('mousedown', handlePointer, true);
      window.removeEventListener('keydown', handleKey);
      window.removeEventListener('scroll', handleScroll, true);
    };
  }, [state, onClose]);

  if (!state) return null;

  const menuWidth = 204;
  const menuHeight = 200;
  const left = Math.max(8, Math.min(state.x, window.innerWidth - menuWidth - 8));
  const top = Math.max(8, Math.min(state.y, window.innerHeight - menuHeight - 8));
  const { target } = state;

  const runReveal = async () => {
    onClose();
    try {
      const res = await api.revealFile(task, target.mount, target.path);
      onNotify?.(res.message || '已在系统文件夹中显示');
    } catch (err) {
      onNotify?.(err instanceof Error ? err.message : '打开文件夹失败', 'error');
    }
  };

  const runOpenExternal = async () => {
    onClose();
    try {
      const res = await api.openFileExternal(task, target.mount, target.path);
      onNotify?.(res.message || '已使用系统默认应用打开');
    } catch (err) {
      onNotify?.(err instanceof Error ? err.message : '默认应用打开失败', 'error');
    }
  };

  const runCopyRelative = async () => {
    onClose();
    const rel = target.path || target.mount;
    const ok = await copyText(rel);
    onNotify?.(ok ? `已复制路径：${rel}` : '复制路径失败', ok ? 'info' : 'error');
  };

  const runCopyAbsolute = async () => {
    onClose();
    try {
      const res = await api.resolveFilePath(task, target.mount, target.path);
      const ok = await copyText(res.path);
      onNotify?.(ok ? '已复制本机完整路径' : '复制路径失败', ok ? 'info' : 'error');
    } catch (err) {
      onNotify?.(err instanceof Error ? err.message : '获取完整路径失败', 'error');
    }
  };

  return (
    <div
      ref={menuRef}
      role="menu"
      className="fixed z-50 w-[204px] rounded-xl border p-1 text-[12.5px] shadow-2xl select-none"
      style={{
        left,
        top,
        backgroundColor: 'var(--bg-elevated)',
        borderColor: 'var(--border-strong)',
        color: 'var(--text-primary)',
      }}
    >
      {onPreview && !target.directory && (
        <button
          type="button"
          role="menuitem"
          onClick={() => {
            onClose();
            onPreview(target);
          }}
          className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-zinc-500/15 cursor-pointer"
        >
          <Eye className="h-3.5 w-3.5 shrink-0 opacity-80" />
          <span>在右侧面板预览</span>
        </button>
      )}
      <button
        type="button"
        role="menuitem"
        onClick={() => void runOpenExternal()}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-zinc-500/15 cursor-pointer"
      >
        <ExternalLink className="h-3.5 w-3.5 shrink-0 opacity-80" />
        <span>{target.directory ? '在资源管理器中打开' : '用系统默认应用打开'}</span>
      </button>
      <button
        type="button"
        role="menuitem"
        onClick={() => void runReveal()}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-zinc-500/15 cursor-pointer"
      >
        <FolderOpen className="h-3.5 w-3.5 shrink-0 opacity-80" />
        <span>在文件夹中显示</span>
      </button>
      <div className="my-1 border-t" style={{ borderColor: 'var(--border-subtle)' }} />
      <button
        type="button"
        role="menuitem"
        onClick={() => void runCopyRelative()}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-zinc-500/15 cursor-pointer"
      >
        <Link2 className="h-3.5 w-3.5 shrink-0 opacity-80" />
        <span>复制相对路径</span>
      </button>
      <button
        type="button"
        role="menuitem"
        onClick={() => void runCopyAbsolute()}
        className="flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-zinc-500/15 cursor-pointer"
      >
        <Copy className="h-3.5 w-3.5 shrink-0 opacity-80" />
        <span>复制本机完整路径</span>
      </button>
    </div>
  );
}
