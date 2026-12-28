interface ArrivalActions {
  dismount: {key: string}
  summon: {key: string, enabled: boolean}
}
export type Action = keyof ArrivalActions
export type TaskKind = 'return' | 'keys' | 'click'
export interface ClickConfig {
  button: 'left' | 'right'
  intervalMs: number
  start: string
  stop: string
}
export interface Role {
  id: string
  name: string
  scene: '雪原' | '苗人洞' | '汗血岭'
  x: number
  y: number
  interval: number
  frameTimeout: number
  revive: boolean
  mountIcon: string | null
  autoKey: {sequence: string, intervalMs: number}
  actions: ArrivalActions
}
export interface GameWindow {
  hwnd: number
  pid: number
  title: string
  width: number
  height: number
}
export type Status = 'idle' | 'running' | 'stopping' | 'paused'
export type ReturnPhase = 'returning' | 'monitoring' | 'reviving' | 'waitingRevive' | 'retrying' | 'observing'
export type States = Record<string, {
  kind: TaskKind | 'learn'
  mountIcon?: string
  status: Status
  step: string
  phase?: ReturnPhase | null
  interval?: number
  lastCheck?: string | null
  battleState?: string | null
  currentKey?: string
  cycles?: number
  count?: number
  hasFailure: boolean
  logs: {time: string, text: string}[]
}>
export interface Preview {src: string, text: string, detail: string}
export interface Bridge {
  load(): Promise<{roles: Role[], keys: string[], windows: GameWindow[], clickConfig: ClickConfig, hotkeyError: string}>
  create(): Promise<Role>
  save(role: Role): Promise<Role>
  remove(id: string): Promise<void>
  windows(): Promise<GameWindow[]>
  status(): Promise<States>
  exportLogs(id: string): Promise<string>
  start(role: Role, hwnd: number, pid: number): Promise<States>
  learnMount(role: Role, hwnd: number, pid: number): Promise<States>
  startAutoKey(role: Role, hwnd: number, pid: number): Promise<States>
  saveClickConfig(config: ClickConfig): Promise<ClickConfig>
  stopClick(): Promise<States>
  stop(id: string|null): Promise<States>
  preview(roleId: string, hwnd: number, pid: number): Promise<Preview>
  failure(id: string): Promise<Preview>
}
declare global { interface Window {pywebview?: {api: Bridge}} }
