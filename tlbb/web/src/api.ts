export type Action = 'dismount' | 'summon' | 'battle'
export interface Role {
  id: string
  name: string
  scene: '雪原' | '苗人洞'
  x: number
  y: number
  interval: number
  revive: boolean
  actions: Record<Action, {enabled: boolean, key: string}>
}
export interface GameWindow {
  hwnd: number
  pid: number
  title: string
  width: number
  height: number
}
export type Status = 'idle' | 'running' | 'stopping' | 'paused'
export type States = Record<string, {
  status: Status
  step: string
  hasFailure: boolean
  logs: {time: string, text: string}[]
}>
export interface Preview {src: string, text: string, detail: string}
export interface Bridge {
  load(): Promise<{roles: Role[], keys: string[], windows: GameWindow[]}>
  create(): Promise<Role>
  save(role: Role): Promise<Role>
  remove(id: string): Promise<void>
  windows(): Promise<GameWindow[]>
  status(): Promise<States>
  start(role: Role, hwnd: number, pid: number): Promise<States>
  stop(id: string|null): Promise<States>
  preview(hwnd: number, pid: number): Promise<Preview>
  failure(id: string): Promise<Preview>
}
declare global { interface Window {pywebview?: {api: Bridge}} }
