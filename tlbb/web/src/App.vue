<script setup lang="ts">
import {computed, ref, onMounted, onUnmounted} from 'vue'
import {MountainSnow, Plus, Square, Image, RefreshCw, Trash2, Save, Play, Waypoints, Monitor,
        ScrollText, X, SlidersHorizontal, Keyboard, MousePointerClick} from 'lucide-vue-next'
import type {Role, Action, Bridge, GameWindow, Preview, States, Status, ClickConfig, TaskKind, ReturnPhase} from './api'

const tabs:Record<TaskKind,string> = {return:'自动回点',click:'鼠标连点',keys:'自动按键'}
const taskNames = {...tabs, learn:'坐骑学习'}
const tab = ref<TaskKind>('return')
const clickDraft = ref<ClickConfig>(), applied = ref<ClickConfig>(), hotkeyError = ref('')
const actionNames: Record<Action,string> = {dismount:'上下马键',summon:'召唤宠物'}
const labels: Record<Status,string> = {running:'运行中',idle:'未运行',stopping:'停止中',paused:'需检查'}
const phaseLabels: Record<ReturnPhase,string> = {returning:'回点执行中',monitoring:'持续监测中',
  reviving:'正在起身',waitingRevive:'等待手动起身',retrying:'自动重试',observing:'暂停输入 · 观察中'}
const roles = ref<Role[]>([]), keys = ref<string[]>([]), windows = ref<GameWindow[]>([])
const selected = ref(''), bindings = ref<Record<string,string>>({}), states = ref<States>({})
const busy = ref(false), previewing = ref(false), message = ref('正在连接本地助手…')
const statusUnavailable = ref(false)
const error = ref(false), preview = ref<Preview>(), deleting = ref(false)
const role = computed(() => roles.value.find(r=>r.id===selected.value))
const state = computed(() => states.value[tab.value==='click' ? 'click' : selected.value])
const status = (id:string):Status => states.value[id]?.status ?? 'idle'
const active = (id:string) => ['running','stopping'].includes(status(id))
function taskTone(task?: States[string]){
  if(statusUnavailable.value) return 'paused'
  if(task?.kind==='return'){
    if(task.status==='paused') return 'halted'
    if(task.status==='running'){
      if(task.phase==='retrying') return 'retrying'
      if(task.phase==='observing' || task.phase==='waitingRevive') return 'observing'
    }
  }
  return task?.status
}
const taskLabel = (task?: States[string]) =>
  statusUnavailable.value ? '状态未同步' : !task ? labels.idle :
    task.status==='paused' && task.kind==='return' ? '已停止 · 需处理' :
    task.status==='running' && task.kind==='learn' ? '学习中' :
    task.status==='running' && task.phase ? phaseLabels[task.phase] : labels[task.status]
const returnState = computed(()=>state.value?.kind==='return' || state.value?.kind==='learn' ? state.value : undefined)
const returnTone = computed(()=>taskTone(returnState.value))
const running = computed(()=>roles.value.filter(r=>active(r.id)).length)
const clicking = computed(()=>active('click'))
const returning = computed(()=>roles.value.some(r=>active(r.id) && ['return','learn'].includes(states.value[r.id].kind)))
const clickWarning = computed(()=>hotkeyError.value || (status('click')==='paused' ? states.value.click.step : ''))
const locked = computed(()=>active(selected.value))
const target = computed(()=>windows.value.find(w=>binding(w)===bindings.value[selected.value]))
const binding = (w:GameWindow) => w.pid + '/' + w.hwnd
let api:Bridge, timer:number, loading=false, revision=0, previewRevision=0
function notify(text:string, bad=false){message.value=text;error.value=bad}
function fail(e:unknown){notify(e instanceof Error ? e.message : String(e),true)}
function applyScenePreset(current:Role){
  if(current.scene==='汗血岭') Object.assign(current,{x:82,y:53})
}
async function run(work:()=>Promise<void>){
  if (busy.value) return
  busy.value=true
  notify('')
  try{await work()}catch(e){fail(e)}finally{busy.value=false}
}
function choose(id:string){
  previewRevision++
  selected.value=id
  preview.value=undefined
  deleting.value=false
  notify('')
}
function switchTab(next:TaskKind){
  tab.value=next
  choose(selected.value)
}
async function refresh(){
  windows.value=await api.windows()
  for (const id in bindings.value){
    if(!windows.value.some(w=>binding(w)===bindings.value[id])) delete bindings.value[id]
  }
  notify('已刷新窗口列表')
}
async function load(){
  if(!window.pywebview?.api?.load || api) return
  api=window.pywebview.api
  await run(async()=>{
    const data=await api.load()
    roles.value=data.roles
    keys.value=data.keys
    windows.value=data.windows
    applied.value=data.clickConfig
    clickDraft.value={...data.clickConfig}
    hotkeyError.value=data.hotkeyError
    choose(data.roles[0].id)
    await poll()
  })
  timer=window.setInterval(poll,400)
}
function updateStates(data:States){
  const result=data[selected.value]
  if(tab.value==='return' && state.value?.kind==='learn' && active(selected.value)
      && result?.kind==='learn' && ['idle','paused'].includes(result.status)){
    notify(result.step,result.status==='paused')
  }
  for(const current of roles.value){
    const icon=data[current.id]?.mountIcon
    if(icon) current.mountIcon=icon
  }
  states.value=data
}
async function poll(){
  if(loading || !api) return
  const seq=revision
  loading=true
  try{
    const data=await api.status()
    if(seq===revision){updateStates(data);statusUnavailable.value=false}
  }
  catch{if(seq===revision) statusUnavailable.value=true}finally{loading=false}
}
async function add(){
  const data=await api.create()
  roles.value.push(data)
  choose(data.id)
}
async function remove(){
  const id=selected.value
  await api.remove(id)
  roles.value=roles.value.filter(r=>r.id!==id)
  delete bindings.value[id]
  choose(roles.value[0].id)
}
async function save(){
  const data=await api.save(role.value!)
  Object.assign(role.value!,data)
  notify('角色配置已保存')
}
async function saveClick(){
  const config=await api.saveClickConfig(clickDraft.value!)
  applied.value=config
  clickDraft.value={...config}
  hotkeyError.value=''
  notify('连点设置已保存，快捷键已生效')
}
async function start(learn=false){
  const w=target.value
  if(!w) return notify('请先选择游戏窗口',true)
  const seq=++revision
  const data=learn ? await api.learnMount(role.value!,w.hwnd,w.pid)
              : tab.value==='keys' ? await api.startAutoKey(role.value!,w.hwnd,w.pid)
                               : await api.start(role.value!,w.hwnd,w.pid)
  if(seq!==revision) return
  revision++
  updateStates(data)
  notify(learn ? '' : tab.value==='return' ? '角色配置已保存' : '配置已保存，任务已启动')
}
async function stop(id:string|null){
  const seq=++revision
  try{
    const data=id==='click' ? await api.stopClick() : await api.stop(id)
    if(seq!==revision) return
    revision++
    updateStates(data)
    notify('已请求停止')
  }catch(e){fail(e)}
}
async function exportLogs(){
  const name=await api.exportLogs(tab.value==='click' ? 'click' : selected.value)
  if(name) notify('日志已导出：'+name)
}
const failedPreview = ref(false)
const expandedLogs = ref(false)
async function inspect(failure=false){
  const id=selected.value, w=target.value
  if(!failure && !w) return notify('请先选择游戏窗口',true)
  const seq=++previewRevision
  const current=()=>seq===previewRevision && !deleting.value &&
    (failure ? state.value?.hasFailure : target.value===w)
  previewing.value=true
  try{
    const data=failure ? await api.failure(id) : await api.preview(id,w!.hwnd,w!.pid)
    if(current()){
      failedPreview.value=failure
      preview.value=data
    }
  }catch(e){if(current()) fail(e)}finally{previewing.value=false}
}
onMounted(()=>{
  window.addEventListener('pywebviewready',load)
  load()
  window.setTimeout(()=>{if(!api) notify('尚未连接桌面服务，请通过 EXE 或 start_web.py 打开。',true)},3500)
})
onUnmounted(()=>{window.clearInterval(timer);window.removeEventListener('pywebviewready',load)})
</script>

<template>
  <header class="flex items-center gap-3">
    <span class="brand"><MountainSnow :size="24"/></span><strong>豆子助手</strong>
    <span class="divider"></span>
    <nav class="flex items-center gap-1" aria-label="助手功能">
      <button v-for="(title,id) in tabs" :key="id" :data-task="id" :aria-pressed="tab===id" :disabled="busy" @click="switchTab(id)">
        <Waypoints v-if="id==='return'"/><MousePointerClick v-else-if="id==='click'"/><Keyboard v-else/>
        {{title}}
        <span v-if="id==='click' && (clicking || clickWarning)" class="badge" :class="clicking?'running':'paused'"
              :title="clicking?'正在连点':clickWarning"></span>
      </button>
    </nav>
    <button class="ml-auto stop" :disabled="!running && !clicking" @click="stop(null)"><Square/>全部停止</button>
  </header>
  <div v-if="role" class="workspace">
    <aside v-if="tab==='click' && applied">
      <h2><Keyboard/>全局快捷键</h2>
      <template v-if="!hotkeyError">
        <div class="line">开始连点 <kbd>{{applied.start}}</kbd></div>
        <div class="line">停止连点 <kbd>{{applied.stop}}</kbd></div>
        <div class="line">已应用 <b>{{applied.button==='left'?'左键':'右键'}} · {{applied.intervalMs}} ms</b></div>
        <small>助手在后台或最小化时也可使用。</small>
      </template>
      <p v-else class="error text-sm">{{hotkeyError}}</p>
      <div class="hint">连点会跟随鼠标移动，作用于光标下的任何应用。移动到其他位置前，请先按停止热键。</div>
    </aside>
    <aside v-else>
      <div class="flex items-center justify-between mb-4">
        <b>角色列表</b><small>{{running}} / {{roles.length}} 运行中</small>
      </div>
      <button v-for="r in roles" :key="r.id" class="person" :aria-pressed="r.id===selected"
        :disabled="busy" @click="choose(r.id)">
        <span class="flex items-center justify-between gap-2">
          <b class="truncate">{{r.name || '未命名'}}</b>
          <span class="badge" :class="taskTone(states[r.id])">{{taskLabel(states[r.id])}}</span>
        </span>
        <small v-if="active(r.id) || taskTone(states[r.id])==='halted'" class="block truncate" :title="states[r.id].step">{{taskNames[states[r.id].kind]}} · {{states[r.id].step}}</small>
        <small v-else-if="tab==='keys'" class="block truncate">{{r.autoKey.sequence || '未设置按键序列'}}</small>
        <small v-else>{{r.scene}} · {{r.x}}, {{r.y}}</small>
      </button>
      <button class="add" :disabled="busy" @click="run(add)"><Plus/>添加角色</button>
      <div v-if="tab==='keys'" class="hint"><span class="flex items-center gap-2"><Monitor/>后台按键</span>
      按键仅发往绑定的窗口，切换到其他应用后仍会继续。请勿最小化目标窗口。同一窗口只能运行一个任务。</div>
      <div v-else class="hint"><span class="flex items-center gap-2"><Monitor/>前台鼠标点击</span>
      回点需要点击时会切换到游戏前台，并重新定位后再点击。</div>
    </aside>
    <main>
      <template v-if="tab==='click' && clickDraft && applied">
        <section class="hero">
          <p>鼠标连点　/　{{labels[status('click')]}}</p>
          <h1>{{state?.count ?? 0}} <span>次点击</span></h1>
          <div class="step" role="status" :class="{error:!!clickWarning || returning}">
            {{returning ? '请先停止回点和坐骑学习，再启动连点' : clickWarning ||
              (clicking ? '按 '+applied.stop+' 停止连点' : '将鼠标移到目标位置，按 '+applied.start+' 开始连点')}}
          </div>
        </section>
        <fieldset class="config mt-4" :disabled="clicking || busy">
          <section>
            <h2><MousePointerClick/>点击设置</h2>
            <label class="line">点击按键<select v-model="clickDraft.button">
              <option value="left">鼠标左键</option><option value="right">鼠标右键</option>
            </select></label>
            <label class="line">点击间隔（ms）<input class="duration" type="number" min="10" max="60000" v-model.number="clickDraft.intervalMs"/></label>
            <small>支持 10 至 60000 毫秒。连点与自动回点不能同时运行。</small>
          </section>
          <section>
            <h2><Keyboard/>快捷键设置</h2>
            <label class="line">开始热键<input class="hotkey" v-model.trim="clickDraft.start" placeholder="Ctrl+F11"/></label>
            <label class="line">停止热键<input class="hotkey" v-model.trim="clickDraft.stop" placeholder="Ctrl+F12"/></label>
            <small>输入组合键名称，如 Ctrl+F8、Alt+S，保存后生效。</small>
          </section>
        </fieldset>
        <div class="toolbar flex gap-2 items-center">
          <span role="status" class="flex-1" :class="{error}">{{message}}</span>
          <button class="primary" :disabled="clicking || busy" @click="run(saveClick)"><Save/>保存并应用</button>
          <button class="stop" :disabled="status('click')!=='running'" @click="stop('click')"><Square/>停止连点</button>
        </div>
      </template>
      <template v-else>
      <section v-if="tab==='return'" class="return-status" :class="returnTone"
        aria-label="回点任务状态" role="status">
        <strong class="badge">{{taskLabel(returnState)}}</strong>
        <span v-if="statusUnavailable">未能读取最新状态，正在重连</span>
        <span v-else-if="returnState?.status==='running' && returnState.phase==='monitoring'">
          到点后继续运行 · 自动战斗{{returnState.battleState || '未确认'}}
        </span>
        <span v-else>{{returnState?.step || '启动回点后将显示当前阶段'}}</span>
        <small v-if="returnTone==='halted'">不会自动恢复，请处理后重新点击「开始回点」</small>
        <small v-else-if="returnTone==='observing'">
          每 {{returnState?.interval ?? role.interval}} 秒只读检查，确认恢复后自动继续<span v-if="returnState?.lastCheck"> · 最近检查 {{returnState.lastCheck}}</span>
        </small>
        <small v-else-if="returnTone==='retrying'">任务仍在运行，无需手动重启</small>
        <small v-else-if="!statusUnavailable && returnState?.status==='running' && returnState.kind==='return'">
          间隔 {{returnState.interval ?? role.interval}} 秒<span v-if="returnState.lastCheck"> · 最近巡检 {{returnState.lastCheck}}</span>
        </small>
      </section>
      <section v-if="tab==='return'" class="hero" :class="{cave:role.scene==='苗人洞'}">
        <p>{{role.name}}　/　回点目标</p>
        <h1>{{role.scene}} <span>({{role.x}}, {{role.y}})</span></h1>
        <div class="step" aria-live="polite">{{clicking ? '请先停止连点，再启动回点' : returnState?.step || (role.mountIcon ? '选择游戏窗口后，点击“开始回点”即可从当前场景出发' : '请先选择游戏窗口，在可骑乘区域学习坐骑后再回点')}}</div>
      </section>
      <section v-else class="hero">
        <p>{{role.name}}　/　自动按键</p>
        <h1>{{state?.kind==='keys' ? state.currentKey || '—' : '—'}} <span>当前按键　·　已循环 {{state?.kind==='keys' ? state.cycles : 0}} 次</span></h1>
        <div class="step">{{state?.kind==='keys' ? state.step : '选择游戏窗口，设置按键序列后开始循环'}}</div>
      </section>
      <div class="flex items-center gap-2 mt-4 mb-4">
        <select class="flex-1 min-w-0" aria-label="游戏窗口" v-model="bindings[selected]" :disabled="locked || busy">
          <option :value="undefined">请选择游戏窗口</option>
          <option v-for="w in windows" :key="binding(w)" :value="binding(w)">{{w.title}} · {{w.width}}×{{w.height}} · #{{w.hwnd}}</option>
        </select>
        <button aria-label="刷新窗口" title="刷新窗口" :disabled="busy" @click="run(refresh)"><RefreshCw/></button>
        <button v-if="tab==='return'" :disabled="!target || previewing" @click="inspect()"><Image/>{{previewing?'识别中…':'识别预览'}}</button>
      </div>
      <fieldset v-if="tab==='keys'" :disabled="locked || busy" class="config sequence">
        <section>
          <h2><Keyboard/>按键序列</h2>
          <textarea v-model="role.autoKey.sequence" rows="3" aria-label="按键序列" placeholder="F1 F2 1 2 3 Q W E" spellcheck="false"></textarea>
          <small>用空格、逗号或换行分隔单键，可重复。支持字母、数字、F1–F12、SPACE、TAB、ENTER、LEFT、NUMPAD0 等。</small>
          <label class="line mt-2">按键间隔（ms）<input class="duration" type="number" min="10" max="60000" v-model.number="role.autoKey.intervalMs"/></label>
          <small>每两次按下之间间隔 10 至 60000 毫秒，最后一个按键后按相同间隔重新开始。</small>
        </section>
      </fieldset>
      <fieldset v-else :disabled="locked || busy" class="config">
        <section>
          <h2><Waypoints/>回点设置</h2>
          <div class="fields">
            <label>角色名<input v-model="role.name" maxlength="24"/></label>
            <label>目标地图<select v-model="role.scene" @change="applyScenePreset(role)">
              <option>雪原</option><option>苗人洞</option><option>汗血岭</option>
            </select></label>
            <label>X 坐标<input type="number" v-model.number="role.x" min="0" max="999"/></label>
            <label>Y 坐标<input type="number" v-model.number="role.y" min="0" max="999"/></label>
            <label>检查间隔（秒）<input type="number" v-model.number="role.interval" min="1" max="3600"/></label>
            <label>识别时限（秒）<input name="frameTimeout" type="number" v-model.number="role.frameTimeout" min="1" max="60"/></label>
          </div>
          <label class="line">死亡后立即起身<input type="checkbox" role="switch" v-model="role.revive"/></label>
          <small class="block mt-2">按检查间隔重试寻路或巡检战斗。识别时限可设 1–60 秒，画面超时后取消本次输入。</small>
        </section>
        <section>
          <h2><SlidersHorizontal/>坐骑与到点动作</h2>
          <div class="line action" v-for="(name,id) in actionNames" :key="id">
            <label v-if="id==='summon'" class="flex items-center gap-2">
              {{name}}<input type="checkbox" role="switch" v-model="role.actions.summon.enabled"/>
            </label>
            <label v-else :for="'key-'+id">{{name}}</label>
            <select class="short" :id="'key-'+id" :aria-label="name+'按键'" v-model="role.actions[id].key">
              <option v-for="k in keys" :key="k">{{k}}</option>
            </select>
          </div>
          <div class="line mount">
            <span v-if="role.mountIcon" class="flex items-center gap-2 running">
              <img :src="'data:image/png;base64,'+role.mountIcon" alt="已学习的坐骑图标"/>已学习
            </span>
            <span v-else class="badge paused">坐骑未学习</span>
            <button :disabled="!target || clicking" @click="run(()=>start(true))">
              <RefreshCw/>{{role.mountIcon?'重新学习':'学习坐骑'}}
            </button>
          </div>
          <small class="block">学习时请在可骑乘区域站定，助手会按两次 {{role.actions.dismount.key}} 核对图标。地府无法学习。{{role.mountIcon?'更换坐骑后请重新学习。':'学习成功后才能回点。'}}</small>
        </section>
      </fieldset>
      <div class="toolbar flex gap-2 items-center">
        <button aria-label="删除角色" title="删除角色" :disabled="locked||busy||roles.length===1" @click="deleting=true"><Trash2/></button>
        <span role="status" class="flex-1" :class="{error}">{{message}}</span>
        <button :disabled="locked||busy" @click="run(save)"><Save/>保存配置</button>
        <button v-if="locked" class="stop" :disabled="status(selected)==='stopping'" @click="stop(selected)"><Square/>停止{{taskNames[states[selected].kind]}}</button>
        <button v-else class="primary" :disabled="busy||!target||(tab==='return' && (clicking || !role.mountIcon))" @click="run(start)"><Play/>{{tab==='keys'?'开始自动按键':'开始回点'}}</button>
      </div>
      </template>
      <section class="logs" :class="{expanded:expandedLogs}">
        <h2><ScrollText/>运行日志
          <button v-if="state?.logs.length" class="ml-auto" :disabled="busy" @click="run(exportLogs)">导出日志</button>
          <button v-if="state?.logs.length" :aria-expanded="expandedLogs" @click="expandedLogs=!expandedLogs">{{expandedLogs?'收起日志':'展开日志'}}</button>
          <button v-if="tab==='return' && state?.hasFailure" class="stop" :disabled="previewing" @click="inspect(true)"><Image/>查看失败画面</button>
        </h2>
        <div v-for="(line,i) in [...(state?.logs || [])].reverse()" :key="i" :class="{error:i===0 && state?.status==='paused'}"><time>{{line.time}}</time><span>{{line.text}}</span></div>
        <small v-if="!state?.logs.length">启动后将在这里显示任务记录。</small>
      </section>
    </main>
  </div>
  <p v-else class="p-8" role="status">{{message}}</p>
  <div v-if="preview||deleting" class="overlay" @click.self="preview=undefined;deleting=false">
    <section v-if="preview" class="vision" role="dialog" aria-label="识别预览">
      <div class="flex items-center gap-3 justify-between mb-2"><b>{{failedPreview?'失败画面':'当前预览'}} · {{preview.text}}</b><button aria-label="关闭预览" @click="preview=undefined"><X/></button></div>
      <p :class="{error:failedPreview}">{{preview.detail}}</p>
      <img :src="preview.src" alt="游戏客户区识别结果"/>
      <div class="legend"><span>搜索范围</span><span>扩大范围</span><span>已确认</span><span>预计点击点</span><span v-if="failedPreview">失败区域</span></div>
    </section>
    <section v-else role="dialog" aria-label="删除角色">
      <p class="mb-5">确定删除「{{role?.name}}」的本地配置吗？</p>
      <div class="flex gap-2 justify-end"><button @click="deleting=false">取消</button><button class="stop" @click="run(remove)">删除配置</button></div>
    </section>
  </div>
</template>
