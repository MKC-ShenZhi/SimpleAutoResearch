import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react';
import { PanelLeftOpen, X } from 'lucide-react';
import { api } from './api';
import { NewResearchView } from './components/NewResearchView';
import { SessionView } from './components/SessionView';
import { Sidebar } from './components/Sidebar';
import type { DeliveryFile, DeliverySnapshot, MetaResponse, TaskListItem, TaskSnapshot } from './types';

const SettingsView = lazy(() =>
  import('./components/SettingsView').then((mod) => ({ default: mod.SettingsView }))
);
const ArtifactDrawer = lazy(() =>
  import('./components/ArtifactDrawer').then((mod) => ({ default: mod.ArtifactDrawer }))
);

type ViewMode = 'new' | 'session' | 'settings';

export function App() {
  const [dark, setDark] = useState(() => localStorage.getItem('sar_theme') !== 'light');
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [drawerOpen, setDrawerOpen] = useState(false);

  const [viewMode, setViewMode] = useState<ViewMode>('new');
  const [meta, setMeta] = useState<MetaResponse | null>(null);
  const [tasks, setTasks] = useState<TaskListItem[]>([]);
  const [activeTask, setActiveTask] = useState<string | null>(null);
  const [snapshot, setSnapshot] = useState<TaskSnapshot | null>(null);
  const [delivery, setDelivery] = useState<DeliverySnapshot | null>(null);
  const [selectedFile, setSelectedFile] = useState<DeliveryFile | null>(null);

  const [reuseOrigin, setReuseOrigin] = useState<{
    from_session: string;
    reuse_version: number;
    reuse: string[];
    label: string;
  } | null>(null);

  const [toast, setToast] = useState<{ msg: string; tone: 'info' | 'error' } | null>(null);
  const activeTaskRef = useRef<string | null>(null);
  const loadSeqRef = useRef(0);
  const sessionCacheRef = useRef<Map<string, { snapshot: TaskSnapshot; delivery: DeliverySnapshot | null }>>(
    new Map()
  );

  useEffect(() => {
    activeTaskRef.current = activeTask;
  }, [activeTask]);

  const notify = useCallback((msg: string, tone: 'info' | 'error' = 'info') => {
    setToast({ msg, tone });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 4000);
    return () => clearTimeout(t);
  }, [toast]);

  useEffect(() => {
    document.documentElement.classList.toggle('dark', dark);
    localStorage.setItem('sar_theme', dark ? 'dark' : 'light');
  }, [dark]);

  const loadMetaAndTasks = useCallback(async () => {
    try {
      const [m, list] = await Promise.all([api.getMeta(), api.getTasks()]);
      setMeta(m);
      setTasks(list);
    } catch (err) {
      notify(err instanceof Error ? err.message : '无法连接本地工作区服务', 'error');
    }
  }, [notify]);

  const loadActiveSession = useCallback(
    async (name: string, options?: { silent?: boolean }) => {
      const seq = ++loadSeqRef.current;
      const taskPromise = api
        .getTask(name)
        .then((snap) => {
          const prev = sessionCacheRef.current.get(name);
          sessionCacheRef.current.set(name, { snapshot: snap, delivery: prev?.delivery ?? null });
          if (activeTaskRef.current === name && loadSeqRef.current === seq) {
            setSnapshot(snap);
          }
          return snap;
        })
        .catch((err) => {
          if (!options?.silent && activeTaskRef.current === name) {
            notify(err instanceof Error ? err.message : '加载会话详情失败', 'error');
          }
          return null;
        });

      const deliveryPromise = api
        .getDelivery(name)
        .then((del) => {
          const prev = sessionCacheRef.current.get(name);
          if (prev) {
            sessionCacheRef.current.set(name, { snapshot: prev.snapshot, delivery: del });
          }
          if (activeTaskRef.current === name && loadSeqRef.current === seq) {
            setDelivery(del);
          }
          return del;
        })
        .catch(() => null);

      await Promise.all([taskPromise, deliveryPromise]);
    },
    [notify]
  );

  useEffect(() => {
    void loadMetaAndTasks();
  }, [loadMetaAndTasks]);

  useEffect(() => {
    if (viewMode === 'session' && activeTask) {
      void loadActiveSession(activeTask);
    }
  }, [viewMode, activeTask, loadActiveSession]);

  // Non-overlapping chained polling so slow ticks never pile up or contend with clicks
  useEffect(() => {
    if (viewMode !== 'session' || !activeTask) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const delayMs = snapshot?.worker_live ? 2200 : 6000;

    const schedule = () => {
      if (cancelled) return;
      timer = setTimeout(async () => {
        if (cancelled) return;
        if (!document.hidden) {
          await Promise.all([
            loadActiveSession(activeTask, { silent: true }),
            api.getTasks().then(setTasks).catch(() => {}),
          ]);
        }
        schedule();
      }, delayMs);
    };
    schedule();

    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [viewMode, activeTask, snapshot?.worker_live, loadActiveSession]);

  const handleSelectTask = (name: string) => {
    activeTaskRef.current = name;
    setActiveTask(name);
    setSelectedFile(null);
    setViewMode('session');
    const cached = sessionCacheRef.current.get(name);
    if (cached) {
      setSnapshot(cached.snapshot);
      setDelivery(cached.delivery);
    } else {
      setSnapshot(null);
      setDelivery(null);
    }
  };

  const handleCreated = async (taskName: string) => {
    await loadMetaAndTasks();
    activeTaskRef.current = taskName;
    setActiveTask(taskName);
    setSnapshot(null);
    setDelivery(null);
    setSelectedFile(null);
    setViewMode('session');
    notify('研究会话已创建并开始运行');
  };

  const handleArchiveTask = async (name: string) => {
    try {
      await api.archiveTask(name);
      sessionCacheRef.current.delete(name);
      if (activeTask === name) {
        activeTaskRef.current = null;
        setActiveTask(null);
        setSnapshot(null);
        setDelivery(null);
        setViewMode('new');
        setDrawerOpen(false);
      }
      await loadMetaAndTasks();
      notify('会话已归档至 runs/.archived/');
    } catch (err) {
      notify(err instanceof Error ? err.message : '归档失败', 'error');
    }
  };

  const handleDeleteTask = async (name: string) => {
    try {
      await api.deleteTask(name);
      sessionCacheRef.current.delete(name);
      if (activeTask === name) {
        activeTaskRef.current = null;
        setActiveTask(null);
        setSnapshot(null);
        setDelivery(null);
        setViewMode('new');
        setDrawerOpen(false);
      }
      await loadMetaAndTasks();
      notify('会话已彻底删除');
    } catch (err) {
      notify(err instanceof Error ? err.message : '删除失败', 'error');
    }
  };

  return (
    <div className="relative flex h-full w-full overflow-hidden">
      {/* Left Sidebar */}
      {sidebarOpen ? (
        <Sidebar
          meta={meta}
          tasks={tasks}
          activeTask={activeTask}
          viewMode={viewMode}
          dark={dark}
          onToggleTheme={() => setDark((d) => !d)}
          onNewResearch={() => {
            setViewMode('new');
            setDrawerOpen(false);
          }}
          onSelectTask={handleSelectTask}
          onRenameTask={async (task, title) => {
            try {
              await api.renameTask(task, title);
              await loadMetaAndTasks();
              if (activeTask === task) await loadActiveSession(task);
              notify('会话标题已更新');
            } catch (err) {
              notify(err instanceof Error ? err.message : '重命名失败', 'error');
            }
          }}
          onArchiveTask={handleArchiveTask}
          onDeleteTask={handleDeleteTask}
          onOpenSettings={() => {
            setViewMode('settings');
            setDrawerOpen(false);
          }}
          onRefresh={() => void loadMetaAndTasks()}
          onCollapse={() => setSidebarOpen(false)}
        />
      ) : (
        <div
          className="flex h-full w-11 shrink-0 flex-col items-center border-r py-3"
          style={{ backgroundColor: 'var(--bg-sidebar)', borderColor: 'var(--border-subtle)' }}
        >
          <button
            onClick={() => setSidebarOpen(true)}
            title="展开侧栏"
            className="rounded-lg p-1.5 opacity-75 hover:opacity-100 cursor-pointer"
          >
            <PanelLeftOpen className="h-4 w-4" />
          </button>
        </div>
      )}

      {/* Center Content */}
      <main className="flex min-w-0 flex-1 overflow-hidden">
        <div className="min-w-0 flex-1 overflow-hidden">
          {viewMode === 'new' ? (
            <NewResearchView
              meta={meta}
              reuseOrigin={reuseOrigin}
              onClearReuse={() => setReuseOrigin(null)}
              onCreated={handleCreated}
              onOpenSettings={() => setViewMode('settings')}
              onNotify={notify}
            />
          ) : viewMode === 'settings' ? (
            <Suspense
              fallback={
                <div className="flex h-full items-center justify-center text-[13.5px]" style={{ color: 'var(--text-muted)' }}>
                  正在加载设置…
                </div>
              }
            >
              <SettingsView onUpdated={loadMetaAndTasks} onNotify={notify} />
            </Suspense>
          ) : snapshot ? (
            <SessionView
              meta={meta}
              snapshot={snapshot}
              delivery={delivery}
              drawerOpen={drawerOpen}
              onToggleDrawer={() => setDrawerOpen((v) => !v)}
              onSelectArtifact={(file) => {
                setSelectedFile(file);
                setDrawerOpen(true);
              }}
              onReuseVersion={(origin) => {
                setReuseOrigin(origin);
                setViewMode('new');
                setDrawerOpen(false);
              }}
              onReload={async () => {
                if (activeTask) await loadActiveSession(activeTask, { silent: true });
                await api.getTasks().then(setTasks).catch(() => {});
              }}
              onNotify={notify}
            />
          ) : (
            <div className="flex h-full items-center justify-center text-[13.5px]" style={{ color: 'var(--text-muted)' }}>
              正在加载会话…
            </div>
          )}
        </div>

        {/* Right Artifact & Evidence Drawer */}
        {viewMode === 'session' && drawerOpen && snapshot && (
          <Suspense
            fallback={
              <aside
                className="flex h-full w-96 shrink-0 items-center justify-center border-l text-[13px]"
                style={{ backgroundColor: 'var(--bg-sidebar)', borderColor: 'var(--border-subtle)', color: 'var(--text-muted)' }}
              >
                正在加载成果预览…
              </aside>
            }
          >
            <ArtifactDrawer
              snapshot={snapshot}
              delivery={delivery}
              selectedFile={selectedFile}
              onSelectFile={setSelectedFile}
              onReuseVersion={(origin) => {
                setReuseOrigin(origin);
                setViewMode('new');
                setDrawerOpen(false);
              }}
              onNotify={notify}
              onClose={() => setDrawerOpen(false)}
            />
          </Suspense>
        )}
      </main>

      {/* Floating Toast */}
      {toast && (
        <div
          className={`fixed bottom-5 right-5 z-50 flex max-w-md items-center gap-2.5 rounded-xl border px-4 py-2.5 text-[13px] shadow-lg ${
            toast.tone === 'error'
              ? 'border-rose-500/40 bg-rose-950/90 text-rose-200'
              : 'border-blue-500/30 bg-slate-900/95 text-slate-100'
          }`}
        >
          <span>{toast.msg}</span>
          <button onClick={() => setToast(null)} className="opacity-70 hover:opacity-100 cursor-pointer">
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}
    </div>
  );
}
