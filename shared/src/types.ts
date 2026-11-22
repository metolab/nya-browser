import type { GeoConfig } from './geo.js';
import { emptyProxyExtra, type ProxyExtra, type ProxyType, type ProxyTypeOrNone } from './proxy.js';
import type { OsType, WindowsRelease } from './osProfiles.js';
import type { WebrtcMode } from './webrtc.js';

export type Role = 'admin' | 'user';

export interface FingerprintConfig {
  seed: string;
  hardwareConcurrency: number;
  deviceMemory: number;
  gpuProfile: string;
  webrtcMode: WebrtcMode;
  geo: GeoConfig;
  os: OsType;
  windowsRelease: WindowsRelease;
}

export interface ProxyConfig {
  type: ProxyTypeOrNone;
  host: string;
  port: number | null;
  username: string;
  password: string;
  extra: ProxyExtra;
  viaProxyId?: string | null;
}

export interface ProxyTargetTestResult {
  url: string;
  ok: boolean;
  status: number | null;
  latencyMs: number | null;
  finalUrl: string | null;
  error: string | null;
}

export interface ProxySummary {
  kind: 'none' | 'saved' | 'custom';
  id: string | null;
  name: string | null;
  type: ProxyTypeOrNone;
  host: string;
  port: number | null;
  username: string;
  viaProxyId: string | null;
  lastTestAt: string | null;
  lastTest: ProxyTestResult | null;
}

export interface ProxyTestResult {
  ok: boolean;
  latencyMs: number | null;
  exitIp: string | null;
  loc: string | null;
  colo: string | null;
  region: string | null;
  error: string | null;
}

/** A proxy that belongs to one session only; its front proxy is a saved one. */
export interface SessionProxy {
  type: ProxyType;
  host: string;
  port: number;
  username: string;
  password: string;
  extra: ProxyExtra;
  viaProxyId: string | null;
  lastTestAt: string | null;
  lastTest: ProxyTestResult | null;
}

export interface ProxyRecord {
  id: string;
  name: string;
  type: ProxyType;
  host: string;
  port: number;
  username: string;
  password: string;
  extra: ProxyExtra;
  viaProxyId: string | null;
  createdAt: string;
  lastTestAt: string | null;
  lastTest: ProxyTestResult | null;
}

export interface UserPublic {
  id: string;
  username: string;
  role: Role;
  disabled: boolean;
  createdAt: string;
}

export interface ApiKey {
  id: string;
  name: string;
  prefix: string;
  createdAt: string;
  lastUsedAt: string | null;
  expiresAt: string | null;
}

export interface SessionGroup {
  id: string;
  name: string;
  parentId: string | null;
  sortOrder: number;
  createdAt: string;
}

export type AccessKind = 'session' | 'folder';

export interface AccessGrant {
  userId: string;
  username?: string;
  kind: AccessKind;
  targetId: string;
  targetName?: string;
  allowNotepad?: boolean;
}

export interface SessionWindow {
  id: string;
  kind: 'main' | 'sub';
  display: number;
  running: boolean;
  ownerUserId: string | null;
  ownerUsername?: string | null;
  vncConnections: number;
  width: number;
  height: number;
  usage?: ProcessUsage;
}

export interface ProcessUsage {
  pid: number | null;
  rssBytes: number;
  cpuPercent: number;
}

export interface GpuUsage {
  available: boolean;
  memBytes: number;
  utilPercent: number;
}

export interface RuntimeInfo {
  running?: boolean;
  display?: number;
  hasProxy?: boolean;
  startedAt?: string;
  cdpPort?: number | null;
  cdpClients?: number;
  windows?: SessionWindow[];
  usage?: ProcessUsage;
}

export interface Session {
  id: string;
  name: string;
  description: string;
  notepad?: string;
  canNotepad?: boolean;
  groupId: string | null;
  proxyId: string | null;
  /** Set instead of `proxyId` when the session uses its own proxy. */
  customProxy: SessionProxy | null;
  /** The proxy the session runs with: the saved one, the custom one, or `none`. */
  proxy: ProxyConfig;
  /** Credential-free summary of the session's active proxy configuration. */
  proxySummary?: ProxySummary;
  fingerprint?: FingerprintConfig;
  /** An IANA name. */
  timezone: string;
  /** A Chrome UI language code. */
  chromeLanguage: string;
  homeUrl: string;
  idleTimeoutMinutes: number;
  webauthn: WebAuthnConfig;
  createdAt: string;
  updatedAt: string;
  runtime: RuntimeInfo;
  passwordCount?: number;
  passkeyCount?: number;
  grants?: AccessGrant[];
}

export type WebAuthnProtocol = 'ctap2' | 'u2f';
export type WebAuthnCtap2Version = 'ctap2_0' | 'ctap2_1' | 'ctap2_2';
export type WebAuthnTransport = 'internal' | 'usb' | 'nfc' | 'ble' | 'cable';
export type WebAuthnProvider = 'google' | 'apple' | 'windows' | '1password' | 'yubikey';

/** CDP `WebAuthn.VirtualAuthenticatorOptions` the server registers on every tab. */
export interface WebAuthnOptions {
  protocol: WebAuthnProtocol;
  ctap2Version: WebAuthnCtap2Version;
  transport: WebAuthnTransport;
  hasResidentKey: boolean;
  hasUserVerification: boolean;
  isUserVerified: boolean;
  automaticPresenceSimulation: boolean;
  hasLargeBlob: boolean;
  hasCredBlob: boolean;
  hasMinPinLength: boolean;
  hasPrf: boolean;
  defaultBackupEligibility: boolean;
  defaultBackupState: boolean;
}

export interface WebAuthnConfig {
  enabled: boolean;
  provider: WebAuthnProvider;
  options: WebAuthnOptions;
}

/**
 * `active` credentials are loaded into the browser. `replaced`: the site registered
 * the same user again. `deleted_by_rp`: the site removed it through the Signal API.
 */
export type PasskeyStatus = 'active' | 'replaced' | 'deleted_by_rp';

/** A stored credential. Binary fields are standard base64, as in CDP `WebAuthn.Credential`. */
export interface Passkey {
  id: string;
  sessionId: string;
  rpId: string;
  credentialId: string;
  isResidentCredential: boolean;
  userHandle: string | null;
  userName: string;
  userDisplayName: string;
  /** PKCS#8 DER. */
  privateKey: string;
  /** -1: no signature counter; assertions then report 0. */
  signCount: number;
  backupEligibility: boolean | null;
  backupState: boolean | null;
  largeBlob: string | null;
  status: PasskeyStatus;
  label: string;
  /** Page origin the credential was created on; empty for imports. */
  origin: string;
  createdAt: string;
  updatedAt: string;
  lastUsedAt: string | null;
}

export type PasskeyEventKind = 'added' | 'asserted' | 'updated' | 'deleted' | 'replaced' | 'imported' | 'removed';

export interface PasskeyEvent {
  /** Monotonic per server; use it as the `after` cursor. */
  seq: number;
  sessionId: string;
  at: string;
  kind: PasskeyEventKind;
  passkeyId: string | null;
  rpId: string;
  credentialId: string;
  signCount: number | null;
  /** Tab URL for browser events. */
  url: string;
  /** Origin derived from the tab URL (http/https), or empty string. */
  origin: string;
  /** `browser` for events raised by a page, otherwise the username. */
  actor: string;
}

export interface CdpClientInfo {
  id: string;
  actorUsername: string;
  apiKeyId: string | null;
  ip: string;
  target: string;
  connectedAt: string;
  lastActivityAt: string;
}

export interface SessionTab {
  targetId: string;
  type: string;
  title: string;
  url: string;
  active: boolean;
}

export interface PageSummaryElement {
  tag: string;
  role: string;
  type: string;
  text: string;
  name: string;
  placeholder: string;
  href: string;
  disabled: boolean;
}

export interface PageSummary {
  targetId: string;
  url: string;
  title: string;
  readyState: string;
  viewport: { width: number; height: number };
  text: string;
  textTruncated: boolean;
  elements: PageSummaryElement[];
}

export interface FileEntry {
  name: string;
  type: 'file' | 'dir';
  size: number | null;
  mtime: string;
}

export type SessionDownloadState = 'in_progress' | 'completed' | 'cancelled' | 'failed';

export interface SessionUpload {
  name: string;
  path: string;
  size: number;
  mtime: string;
}

export interface SessionDownload {
  id: string;
  name: string;
  path: string;
  url: string;
  state: SessionDownloadState;
  receivedBytes: number;
  totalBytes: number;
  startedAt: string;
  updatedAt: string;
  missing?: boolean;
}

export interface LocalFileJob {
  id: string;
  path: string;
  name: string;
  total: number;
  state: 'active' | 'completed' | 'cancelled' | 'error';
}

export type ClipboardKind = 'text' | 'image' | 'files';

export interface SessionClipboard {
  kind: ClipboardKind;
  text: string;
  files?: string[];
}

export interface SessionFileChooser {
  open: boolean;
  title: string;
}

export interface SessionTransfer {
  chooser: SessionFileChooser | null;
  uploads: SessionUpload[];
  downloads: SessionDownload[];
  localJobs: LocalFileJob[];
}

export interface AuditLog {
  id: string;
  at: string;
  actorId: string | null;
  actorUsername: string | null;
  action: string;
  resourceType: string | null;
  resourceId: string | null;
  ip: string | null;
  success: boolean;
  detail: Record<string, unknown> | null;
}

export interface HostMetrics {
  loadavg: number[];
  cpuPercent: number;
  memory: {
    totalBytes: number;
    usedBytes: number;
    freeBytes: number;
  };
  disk: {
    path: string;
    totalBytes: number;
    usedBytes: number;
    freeBytes: number;
  };
  uptimeSeconds: number;
}

export interface SessionUsage {
  sessionId: string;
  name: string;
  running: boolean;
  chrome: ProcessUsage;
  cpuPercent: number;
  rssBytes: number;
  diskBytes: number;
  gpu: GpuUsage;
  windows: SessionWindow[];
}

export interface MonitorSnapshot {
  at: string;
  host: HostMetrics;
  sessions: SessionUsage[];
}

export interface SessionPassword {
  origin: string;
  username: string;
  password: string;
  note: string;
}

export interface BackupManifest {
  version: 1;
  exportedAt: string;
  name: string;
  description: string;
  notepad?: string;
  timezone: string;
  chromeLanguage?: string;
  homeUrl: string;
  idleTimeoutMinutes?: number;
  fingerprint: FingerprintConfig;
  proxy: {
    id: string | null;
    name: string | null;
    type: ProxyTypeOrNone;
    host: string;
    port: number | null;
    username: string;
    extra?: ProxyExtra;
  };
  customProxy?: SessionProxy | null;
  passwords?: SessionPassword[];
  webauthn?: WebAuthnConfig;
  passkeys?: Passkey[];
}

export interface LiveSession {
  session: Session;
  windows: SessionWindow[];
  chrome: ProcessUsage;
  viewerCount: number;
  cdpClients: number;
}

/** An empty home URL opens Chrome's new tab page, as a fresh Chrome install does. */
export const DEFAULT_HOME_URL = '';
export const NEW_TAB_URL = 'chrome://newtab/';

export const emptyProxy = (): ProxyConfig => ({
  type: 'none',
  host: '',
  port: null,
  username: '',
  password: '',
  extra: emptyProxyExtra(),
  viaProxyId: null,
});
