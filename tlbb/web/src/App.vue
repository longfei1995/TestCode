<script setup lang="ts">
import {computed, ref, onMounted, onUnmounted} from 'vue'
import {MountainSnow, Plus, Square, Image, RefreshCw, Trash2, Save, Play, Waypoints, Monitor, ScrollText, X, SlidersHorizontal} from 'lucide-vue-next'
import type {Role, Action, Bridge, GameWindow, Preview, States, Status} from './api'

const actionNames: Record<Action,string> = {dismount:'到点下马',summon:'召唤宠物',battle:'开启战斗'}
const labels: Record<Status,string> = {running:'运行中',idle:'未运行',stopping:'停止中',paused:'需检查'}
const roles = ref<Role[]>([]), keys = ref<string[]>([]), windows = ref<GameWindow[]>([])
const selected = ref(''), bindings = ref<Record<string,string>>({}), states = ref<States>({})
const busy = ref(false), previewing = ref(false), message = ref('正在连接本地助手…')
const error = ref(false), preview = ref<Preview>(), deleting = ref(false)
const role = computed(() => roles.value.find(r=>r.id===selected.value))
const state = computed(() => states.value[selected.value])
const status = (id:string):Status => states.value[id]?.status ?? 'idle'
const active = (id:string) => ['running','stopping'].includes(status(id))
const running = computed(()=>roles.value.filter(r=>active(r.id)).length)
const locked = computed(()=>active(selected.value))
const target = computed(()=>windows.value.find(w=>binding(w)===bindings.value[selected.value]))
const binding = (w:GameWindow) => w.pid + '/' + w.hwnd
let api:Bridge, timer:number, loading=false, revision=0
function notify(text:string, bad=false){message.value=text;error.value=bad}
function fail(e:unknown){notify(e instanceof Error ? e.message : String(e),true)}
async function run(work:()=>Promise<void>){
  if (busy.value) return
  busy.value=true
  notify('')
  try{await work()}catch(e){fail(e)}finally{busy.value=false}
}
function choose(id:string){
  selected.value=id
  preview.value=undefined
  deleting.value=false
  notify('')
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
    choose(data.roles[0].id)
    await poll()
  })
  timer=window.setInterval(poll,850)
}
async function poll(){
  if(loading || !api) return
  const seq=revision
  loading=true
  try{const data=await api.status();if(seq===revision) states.value=data}
  catch(e){fail(e)}finally{loading=false}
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
async function start(){
  const w=target.value
  if(!w) return notify('请先选择游戏窗口',true)
  const data=await api.start(role.value!,w.hwnd,w.pid)
  revision++
  states.value=data
  notify('配置已保存，任务已启动')
}
async function stop(id:string|null){
  try{
    const data=await api.stop(id)
    revision++
    states.value=data
    notify('已请求停止')
  }catch(e){fail(e)}
}
const failedPreview = ref(false)
async function inspect(failure=false){
  const id=selected.value, w=target.value
  if(!failure && !w) return notify('请先选择游戏窗口',true)
  previewing.value=true
  try{
    const data=failure ? await api.failure(id) : await api.preview(w!.hwnd,w!.pid)
    if(selected.value===id && (failure ? state.value?.hasFailure : target.value===w)){
      failedPreview.value=failure
      preview.value=data
    }
  }catch(e){fail(e)}finally{previewing.value=false}
}
onMounted(()=>{
  window.addEventListener('pywebviewready',load)
  load()
  window.setTimeout(()=>{if(!api) notify('尚未连接桌面服务，请通过新版 EXE 或 start_web.py 打开。',true)},3500)
})
onUnmounted(()=>{window.clearInterval(timer);window.removeEventListener('pywebviewready',load)})
</script>

<template>
  <header class="flex items-center gap-3">
    <span class="brand"><MountainSnow :size="24"/></span><strong>豆子助手</strong>
    <span class="divider"></span><span class="subtitle">自动回点</span>
    <button class="ml-auto stop" :disabled="!running" @click="stop(null)"><Square/>全部停止</button>
  </header>
  <div v-if="role" class="workspace">
    <aside>
      <div class="flex items-center justify-between mb-4">
        <b>角色列表</b><small>{{running}} / {{roles.length}} 运行中</small>
      </div>
      <button v-for="r in roles" :key="r.id" class="person" :aria-pressed="r.id===selected"
        :disabled="busy" @click="choose(r.id)">
        <span class="flex items-center justify-between gap-2">
          <b class="truncate">{{r.name || '未命名'}}</b>
          <span class="badge" :class="status(r.id)">{{labels[status(r.id)]}}</span>
        </span>
        <small>{{r.scene}} · {{r.x}}, {{r.y}}</small>
      </button>
      <button class="add" :disabled="busy" @click="run(add)"><Plus/>添加角色</button>
      <div class="hint"><span class="flex items-center gap-2"><Monitor/>后台优先</span>
      后台画面或操作无法确认时，助手会尝试切换到游戏前台。</div>
    </aside>
    <main>
      <section class="hero" :class="{cave:role.scene==='苗人洞'}">
        <p>{{role.name}}　/　回点目标</p>
        <h1>{{role.scene}} <span>({{role.x}}, {{role.y}})</span></h1>
        <div class="step" aria-live="polite">{{state?.step || '选择游戏窗口后，点击“开始回点”即可从当前场景出发'}}</div>
      </section>
      <div class="flex items-center gap-2 mt-4 mb-4">
        <select class="flex-1 min-w-0" aria-label="游戏窗口" v-model="bindings[selected]" :disabled="locked || busy">
          <option :value="undefined">请选择游戏窗口</option>
          <option v-for="w in windows" :key="binding(w)" :value="binding(w)">{{w.title}} · {{w.width}}×{{w.height}} · #{{w.hwnd}}</option>
        </select>
        <button aria-label="刷新窗口" title="刷新窗口" :disabled="busy" @click="run(refresh)"><RefreshCw/></button>
        <button :disabled="!target || previewing" @click="inspect()"><Image/>{{previewing?'识别中…':'识别预览'}}</button>
      </div>
      <fieldset :disabled="locked || busy" class="config">
        <section>
          <h2><Waypoints/>回点设置</h2>
          <div class="fields">
            <label>角色名<input v-model="role.name" maxlength="24"/></label>
            <label>目标地图<select v-model="role.scene"><option>雪原</option><option>苗人洞</option></select></label>
            <label>X 坐标<input type="number" v-model.number="role.x" min="0" max="999"/></label>
            <label>Y 坐标<input type="number" v-model.number="role.y" min="0" max="999"/></label>
          </div>
          <label class="line">检查间隔（秒）<input class="short" type="number" v-model.number="role.interval" min="1" max="3600"/></label>
          <label class="line">死亡后立即起身<input type="checkbox" role="switch" v-model="role.revive"/></label>
        </section>
        <section>
          <h2><SlidersHorizontal/>到点动作</h2>
          <div class="line action" v-for="(name,id) in actionNames" :key="id">
            <label class="flex items-center gap-2"><input type="checkbox" role="switch" v-model="role.actions[id].enabled"/>{{name}}</label>
            <select class="short" :aria-label="name+'按键'" v-model="role.actions[id].key">
              <option v-for="k in keys" :key="k">{{k}}</option>
            </select>
          </div>
          <small class="block mt-3">下马键也用于上马。请用识别预览核对骑乘和步行状态。途中落马后若仍在移动，将继续步行。</small>
        </section>
      </fieldset>
      <div class="toolbar flex gap-2 items-center">
        <button aria-label="删除角色" title="删除角色" :disabled="locked||busy||roles.length===1" @click="deleting=true"><Trash2/></button>
        <span role="status" class="flex-1" :class="{error}">{{message}}</span>
        <button :disabled="locked||busy" @click="run(save)"><Save/>保存配置</button>
        <button v-if="locked" class="stop" :disabled="status(selected)==='stopping'" @click="stop(selected)"><Square/>停止任务</button>
        <button v-else class="primary" :disabled="busy||!target" @click="run(start)"><Play/>开始回点</button>
      </div>
      <section class="logs">
        <h2><ScrollText/>运行日志
          <button v-if="state?.hasFailure" class="ml-auto stop" :disabled="previewing" @click="inspect(true)"><Image/>查看失败画面</button>
        </h2>
        <div v-for="(line,i) in [...(state?.logs || [])].reverse()" :key="i"><time>{{line.time}}</time>{{line.text}}</div>
        <small v-if="!state?.logs.length">启动后将在这里显示当前角色的识别和操作记录。</small>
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
