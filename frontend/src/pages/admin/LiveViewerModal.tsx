import { useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import {
  ChevronDownIcon,
  ChevronUpIcon,
  ClipboardIcon,
  EyeIcon,
  FolderIcon,
  KeyRoundIcon,
  Maximize2Icon,
  Minimize2Icon,
  MoreHorizontalIcon,
  MousePointer2Icon,
  PowerIcon,
  RotateCwIcon,
  ScanIcon,
  ShieldCheckIcon,
  StickyNoteIcon,
  XIcon,
} from 'lucide-react';
import type { Session, SessionWindow } from '@nya/shared';
import { api } from '../../api/client';
import ClipboardPanel from '../../components/ClipboardPanel';
import DownloadToast from '../../components/DownloadToast';
import FilePanel from '../../components/FilePanel';
import FilePreview from '../../components/FilePreview';
import NotepadPanel from '../../components/NotepadPanel';
import { SessionPasskeysDialog } from '../../components/SessionPasskeysDialog';
import { SessionPasswordsDialog } from '../../components/SessionPasswordsDialog';
import UploadDialog from '../../components/UploadDialog';
import VncViewer from '../../components/VncViewer';
import DeskFloat from '../../desk/DeskFloat';
import { useClipboardSync } from '../../lib/useClipboardSync';
import { useSessionFiles } from '../../lib/useSessionFiles';
import { vncWindowExtra } from '../../lib/vnc';
import { requestPointerRelease } from '../../lib/vncSession';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { cn } from '@/lib/utils';

type FitMode = 'fit' | 'actual';

type Props = {
  session: Session;
  windows: SessionWindow[];
  windowId: string;
  windowSnapshot: SessionWindow;
  onSelectWindow: (windowId: string) => void;
  onRefreshLive: () => Promise<void> | void;
  onClose: () => void;
};

function windowSize(w: SessionWindow) {
  const width = w.width > 0 ? w.width : 1280;
  const height = w.height > 0 ? w.height : 720;
  return { width, height };
}

function windowLabel(w: SessionWindow) {
  const size = windowSize(w);
  return `${w.ownerUsername || '空闲'} · ${w.id} (${size.width}×${size.height})`;
}

export default function LiveViewerModal({
  session,
  windows,
  windowId,
  windowSnapshot,
  onSelectWindow,
  onRefreshLive,
  onClose,
}: Props) {
  const liveWindow = windows.find((w) => w.id === windowId) || null;
  const activeWindow = liveWindow || windowSnapshot;
  const windowAlive = Boolean(liveWindow);
  const subId = vncWindowExtra(windowId);
  const geom = windowSize(activeWindow);

  const [control, setControl] = useState(false);
  const [fitMode, setFitMode] = useState<FitMode>('fit');
  const [barCollapsed, setBarCollapsed] = useState(false);
  const [browserFullscreen, setBrowserFullscreen] = useState(() => Boolean(document.fullscreenElement));
  const [tabTitle, setTabTitle] = useState('');

  const [clipOpen, setClipOpen] = useState(false);
  const [filesOpen, setFilesOpen] = useState(false);
  const [filesTab, setFilesTab] = useState<'uploads' | 'downloads'>('uploads');
  const [uploadOpen, setUploadOpen] = useState(false);
  const [notepadOpen, setNotepadOpen] = useState(false);
  const [passwordsOpen, setPasswordsOpen] = useState(false);
  const [passkeysOpen, setPasskeysOpen] = useState(false);

  const chooserToken = useRef('');

  const clip = useClipboardSync({
    sessionId: session.id,
    subId,
    enabled: windowAlive,
    defaultAuto: false,
    readOnly: !control,
  });

  const files = useSessionFiles({
    sessionId: session.id,
    subId,
    enabled: windowAlive,
    onText: (text) => clip.pushFromPaste(text),
    onClipboardKind: clip.markRemoteKind,
  });

  const handleClose = useCallback(() => {
    if (document.fullscreenElement) {
      void document.exitFullscreen().catch(() => undefined);
    }
    onClose();
  }, [onClose]);

  const toggleBrowserFullscreen = useCallback(async () => {
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen();
      } else {
        await document.documentElement.requestFullscreen();
      }
    } catch {
      toast.error('当前浏览器不支持或拒绝了全屏请求');
    }
  }, []);

  useEffect(() => {
    const onFsChange = () => setBrowserFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener('fullscreenchange', onFsChange);
    return () => document.removeEventListener('fullscreenchange', onFsChange);
  }, []);

  // Automatically release native fullscreen if this modal unmounts while fullscreen.
  useEffect(
    () => () => {
      if (document.fullscreenElement) {
        void document.exitFullscreen().catch(() => undefined);
      }
    },
    [],
  );

  // Pull remote clipboard once when opening the clipboard panel or switching windows while open.
  useEffect(() => {
    if (!clipOpen || !windowAlive) return;
    void clip.pull().catch(() => undefined);
  }, [clipOpen, windowAlive, session.id, subId, clip.pull]);

  // Only pop UploadDialog on remote file-chooser when admin is actively controlling the window.
  useEffect(() => {
    const chooser = files.transfer.chooser;
    if (!control || !chooser?.open) {
      chooserToken.current = '';
      return;
    }
    const token = chooser.title || 'open';
    if (chooserToken.current === token) return;
    chooserToken.current = token;
    requestPointerRelease();
    setUploadOpen(true);
  }, [control, files.transfer.chooser]);

  // Poll active Chrome tab title for the watched window.
  useEffect(() => {
    if (!windowAlive) {
      setTabTitle('');
      return undefined;
    }
    let cancelled = false;
    const pull = async () => {
      try {
        const data = await api.getChromeTitle(session.id, subId);
        if (!cancelled) setTabTitle(data.title || '');
      } catch {
        /* window may have closed */
      }
    };
    void pull();
    const timer = window.setInterval(() => void pull(), 2000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [session.id, subId, windowAlive]);

  const closeWatchedWindow = async () => {
    try {
      await api.closeWindow(session.id, windowId);
      toast.success('已关闭窗口');
      await onRefreshLive();
      const remaining = windows.find((w) => w.id !== windowId);
      if (remaining) onSelectWindow(remaining.id);
      else handleClose();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  const restartWatchedSession = async () => {
    try {
      await api.restartSession(session.id);
      toast.success('会话正在重启');
      await onRefreshLive();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div
      className="fixed inset-0 z-40 flex flex-col bg-black text-foreground"
      role="dialog"
      aria-modal="true"
      aria-label={`观看 ${session.name}`}
    >
      {!barCollapsed ? (
        <header className="flex shrink-0 flex-wrap items-center gap-2 border-b border-border bg-card/95 px-3 py-2 backdrop-blur-md">
          <div className="flex min-w-0 flex-1 items-center gap-2">
            <Badge
              variant={control ? 'default' : 'secondary'}
              className="shrink-0 gap-1"
            >
              {control ? <MousePointer2Icon className="size-3" /> : <EyeIcon className="size-3" />}
              {control ? '操控中' : '观看中'}
            </Badge>
            <div className="truncate text-sm font-semibold" title={session.name}>
              {session.name}
            </div>
            {windows.length > 1 ? (
              <Select value={windowId} onValueChange={onSelectWindow}>
                <SelectTrigger size="sm" className="h-7 max-w-60 text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent position="popper">
                  {windows.map((w) => (
                    <SelectItem key={w.id} value={w.id} className="text-xs">
                      {windowLabel(w)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            ) : (
              <span className="shrink-0 text-xs text-muted-foreground">
                {activeWindow.ownerUsername || '空闲'} · {activeWindow.id} · {geom.width}×{geom.height}
              </span>
            )}
            {tabTitle ? (
              <span
                className="hidden min-w-0 truncate text-xs text-muted-foreground lg:inline"
                title={tabTitle}
              >
                · {tabTitle}
              </span>
            ) : null}
          </div>

          <div className="flex shrink-0 items-center gap-1.5">
            <Button
              size="sm"
              variant={control ? 'default' : 'outline'}
              disabled={!windowAlive}
              onClick={() => setControl((v) => !v)}
            >
              <MousePointer2Icon />
              {control ? '停止操控' : '开启操控'}
            </Button>

            <Button
              size="sm"
              variant={clipOpen ? 'secondary' : 'outline'}
              disabled={!windowAlive}
              onClick={() => setClipOpen((v) => !v)}
              title="剪贴板"
            >
              <ClipboardIcon />
              <span className="hidden sm:inline">剪贴板</span>
            </Button>

            <Button
              size="sm"
              variant={filesOpen ? 'secondary' : 'outline'}
              disabled={!windowAlive}
              onClick={() => setFilesOpen((v) => !v)}
              title="文件管理"
            >
              <FolderIcon />
              <span className="hidden sm:inline">文件</span>
            </Button>

            <Button
              size="sm"
              variant={notepadOpen ? 'secondary' : 'outline'}
              onClick={() => setNotepadOpen((v) => !v)}
              title="Notepad"
            >
              <StickyNoteIcon />
              <span className="hidden md:inline">Notepad</span>
            </Button>

            <Button
              size="sm"
              variant={fitMode === 'actual' ? 'secondary' : 'outline'}
              onClick={() => setFitMode((m) => (m === 'fit' ? 'actual' : 'fit'))}
              title={fitMode === 'fit' ? '切换为 1:1 原始尺寸（不改变远程分辨率）' : '切换为适应屏幕'}
            >
              <ScanIcon />
              <span className="hidden xl:inline">{fitMode === 'fit' ? '适应' : '1:1'}</span>
            </Button>

            <Button
              size="icon-sm"
              variant="outline"
              onClick={() => void toggleBrowserFullscreen()}
              title={browserFullscreen ? '退出浏览器全屏' : '浏览器全屏'}
              aria-label={browserFullscreen ? '退出浏览器全屏' : '浏览器全屏'}
            >
              {browserFullscreen ? <Minimize2Icon /> : <Maximize2Icon />}
            </Button>

            <Button
              size="icon-sm"
              variant="outline"
              onClick={() => setBarCollapsed(true)}
              title="收起顶栏（纯画面模式）"
              aria-label="收起顶栏"
            >
              <ChevronUpIcon />
            </Button>

            <DropdownMenu modal={false}>
              <DropdownMenuTrigger asChild>
                <Button size="icon-sm" variant="outline" title="更多操作" aria-label="更多操作">
                  <MoreHorizontalIcon />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="min-w-44">
                <DropdownMenuItem onSelect={() => setPasswordsOpen(true)}>
                  <KeyRoundIcon />
                  已保存密码
                </DropdownMenuItem>
                <DropdownMenuItem onSelect={() => setPasskeysOpen(true)}>
                  <ShieldCheckIcon />
                  通行密钥
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem onSelect={() => void restartWatchedSession()}>
                  <RotateCwIcon />
                  重启会话
                </DropdownMenuItem>
                <DropdownMenuItem
                  disabled={!windowAlive}
                  variant="destructive"
                  onSelect={() => void closeWatchedWindow()}
                >
                  <PowerIcon />
                  关闭此窗口
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>

            <Button size="sm" variant="ghost" onClick={handleClose} title="退出观看">
              <XIcon />
              <span className="hidden sm:inline">关闭</span>
            </Button>
          </div>
        </header>
      ) : (
        <div className="pointer-events-none fixed inset-x-0 top-2 z-[45] flex justify-center">
          <div className="pointer-events-auto flex items-center gap-1 rounded-full border border-border bg-card/85 px-2 py-1 shadow-lg backdrop-blur-md opacity-75 transition-opacity hover:opacity-100">
            <Badge variant={control ? 'default' : 'secondary'} className="text-[11px]">
              {control ? '操控中' : '观看中'}
            </Badge>
            <span className="max-w-36 truncate px-1 text-xs font-medium">{session.name}</span>
            <Button
              size="icon-xs"
              variant={control ? 'default' : 'ghost'}
              disabled={!windowAlive}
              onClick={() => setControl((v) => !v)}
              title={control ? '停止操控' : '开启操控'}
            >
              <MousePointer2Icon />
            </Button>
            <Button
              size="icon-xs"
              variant={clipOpen ? 'secondary' : 'ghost'}
              disabled={!windowAlive}
              onClick={() => setClipOpen((v) => !v)}
              title="剪贴板"
            >
              <ClipboardIcon />
            </Button>
            <Button
              size="icon-xs"
              variant={filesOpen ? 'secondary' : 'ghost'}
              disabled={!windowAlive}
              onClick={() => setFilesOpen((v) => !v)}
              title="文件管理"
            >
              <FolderIcon />
            </Button>
            <Button
              size="icon-xs"
              variant="ghost"
              onClick={() => void toggleBrowserFullscreen()}
              title={browserFullscreen ? '退出浏览器全屏' : '浏览器全屏'}
            >
              {browserFullscreen ? <Minimize2Icon /> : <Maximize2Icon />}
            </Button>
            <Button
              size="icon-xs"
              variant="ghost"
              onClick={() => setBarCollapsed(false)}
              title="展开顶栏"
              aria-label="展开顶栏"
            >
              <ChevronDownIcon />
            </Button>
            <Button
              size="icon-xs"
              variant="ghost"
              onClick={handleClose}
              title="退出观看"
              aria-label="退出观看"
            >
              <XIcon />
            </Button>
          </div>
        </div>
      )}

      <div
        className={cn(
          'relative min-h-0 flex-1 bg-black',
          fitMode === 'actual' ? 'overflow-auto' : 'overflow-hidden',
        )}
      >
        {windowAlive ? (
          <div
            className={cn(
              fitMode === 'actual'
                ? 'flex min-h-full min-w-full items-center justify-center p-2'
                : 'h-full w-full',
            )}
          >
            <div
              className={cn(
                fitMode === 'actual' ? 'shrink-0 overflow-hidden bg-black shadow-lg' : 'h-full w-full',
              )}
              style={fitMode === 'actual' ? { width: geom.width, height: geom.height } : undefined}
            >
              <VncViewer
                sessionId={session.id}
                subId={subId}
                focused
                title={session.name}
                remoteWidth={geom.width}
                remoteHeight={geom.height}
                viewOnly={!control}
                resizeRemote={false}
                transferPaused={files.paused}
                onFocus={() => {
                  if (control) void clip.flushLocal();
                }}
                onRemoteClipboard={() => {
                  if (control && clip.auto) void clip.flushRemote('auto').catch(() => undefined);
                }}
                onLocalPaste={
                  control
                    ? async (data) => {
                        if (uploadOpen) return 'done';
                        const policy = files.transfer.chooser?.open ? 'text-only' : true;
                        const result = await files.ingestPaste(data, policy);
                        return result.inject ? 'inject' : 'done';
                      }
                    : undefined
                }
              />
            </div>
          </div>
        ) : (
          <div className="flex h-full flex-col items-center justify-center gap-3 p-6 text-center text-sm text-muted-foreground">
            <p className="text-base font-medium text-white">当前窗口已关闭或会话已停止</p>
            <p className="text-xs text-neutral-400">
              {windows.length > 0 ? '该会话仍有其他在线窗口，可以切换继续观看。' : '点击关闭返回在线会话列表。'}
            </p>
            <div className="flex gap-2">
              {windows.length > 0 ? (
                <Button size="sm" onClick={() => onSelectWindow(windows[0].id)}>
                  切换到 {windows[0].ownerUsername || windows[0].id}
                </Button>
              ) : null}
              <Button size="sm" variant="outline" onClick={handleClose}>
                退出观看
              </Button>
            </div>
          </div>
        )}

        {files.paused ? (
          <div className="pointer-events-none absolute inset-x-0 bottom-3 z-[45] flex justify-center">
            <div className="rounded-full border bg-card/90 px-3 py-1 text-xs text-muted-foreground shadow">
              传输中，画面已暂停
            </div>
          </div>
        ) : null}
      </div>

      {clipOpen ? (
        <DeskFloat
          title="剪贴板"
          subtitle={`${session.name} · ${control ? '双向可写' : '只读观看'}`}
          onClose={() => setClipOpen(false)}
          className="right-3 top-14 z-[45]"
        >
          <ClipboardPanel
            text={clip.text}
            onTextChange={clip.onTextChange}
            auto={clip.auto}
            onAutoChange={clip.setAuto}
            ready={windowAlive}
            busy={clip.busy}
            readOnly={!control}
            permission={clip.permission}
            status={clip.status}
            onPull={clip.pull}
            onPush={clip.push}
            onRequestPermission={clip.requestPermission}
          />
        </DeskFloat>
      ) : null}

      {filesOpen ? (
        <DeskFloat
          title="文件管理"
          subtitle={session.name}
          onClose={() => setFilesOpen(false)}
          className={cn(
            'top-14 z-[45] w-96',
            clipOpen ? 'right-[20rem]' : 'right-3',
          )}
          bodyClassName="h-72"
        >
          <FilePanel
            tab={filesTab}
            onTab={setFilesTab}
            uploads={files.transfer.uploads}
            downloads={files.transfer.downloads}
            onUpload={() => setUploadOpen(true)}
            onRefresh={() => void files.refresh()}
            onDownload={files.downloadToLocal}
            onRemove={files.remove}
            onPreview={files.openPreview}
          />
        </DeskFloat>
      ) : null}

      {notepadOpen ? (
        <NotepadPanel
          sessionId={session.id}
          sessionName={session.name}
          onClose={() => setNotepadOpen(false)}
          className="left-3 top-14 z-[45] w-96"
        />
      ) : null}

      {windowAlive ? (
        <DownloadToast
          sessionId={session.id}
          ready={files.ready}
          downloads={files.transfer.downloads}
          onOpen={(path, name, size) => files.openPreview(path, name, size)}
          onSave={files.downloadToLocal}
        />
      ) : null}

      {files.preview ? (
        <FilePreview
          sessionId={session.id}
          path={files.preview.path}
          name={files.preview.name}
          size={files.preview.size}
          onClose={() => files.setPreview(null)}
        />
      ) : null}

      <UploadDialog
        open={uploadOpen}
        chooserOpen={Boolean(files.transfer.chooser?.open)}
        uploading={files.uploading}
        ratio={files.uploadRatio}
        note={files.note}
        onOpenChange={(open) => {
          setUploadOpen(open);
          if (!open) requestPointerRelease();
        }}
        onFiles={async (picked) => {
          requestPointerRelease();
          const result = await files.ingestFiles(picked, 'picker', false);
          if (result.ok) setUploadOpen(false);
        }}
        onPaste={async (data) => {
          requestPointerRelease();
          const result = await files.ingestPaste(data, false);
          if (result.ok) setUploadOpen(false);
        }}
      />

      {files.uploading && !uploadOpen ? (
        <div className="fixed top-14 left-1/2 z-[60] -translate-x-1/2 rounded-full border bg-card px-3 py-1 text-xs shadow">
          {files.note || '正在上传…'} {Math.round(files.uploadRatio * 100)}%
        </div>
      ) : null}

      <SessionPasswordsDialog
        session={passwordsOpen ? session : null}
        onClose={() => setPasswordsOpen(false)}
      />

      <SessionPasskeysDialog
        session={passkeysOpen ? session : null}
        onClose={() => setPasskeysOpen(false)}
        onChange={() => void onRefreshLive()}
      />
    </div>
  );
}
