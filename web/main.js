import {createApp,ref,computed} from 'vue/dist/vue.esm-bundler.js'
import {ElButton,ElSlider,ElMessage,ElMessageBox} from 'element-plus'
import 'element-plus/dist/index.css'
import './style.css'
import template from './view.html?raw'

createApp({template,components:{ElButton,ElSlider},setup(){
const token=ref(''),status=ref(null),tab=ref(0),voices=ref([]),jobs=ref([]),keys=ref([]),id=ref(''),text=ref(''),speed=ref(1),volume=ref(1),busy=ref(false),url=ref(''),rec=ref(false),file=ref(null)
const ready=computed(()=>voices.value.filter(v=>v.status==='ready'))
const labels={failed:'失败',cancelled:'已取消',processing:'处理中',pending:'排队中',completed:'完成',ready:'可用',expired:'已过期'}
let recorder,session=0
async function api(path,method='GET',body){
 const headers={Authorization:'Bearer '+token.value}
 if(body && !(body instanceof FormData)){headers['Content-Type']='application/json';body=JSON.stringify(body)}
 const res=await fetch('/api/v1/'+path,{method,headers,body})
 if(!res.ok){const e=await res.json().catch(()=>({}));throw Error(typeof e.detail==='string'?e.detail:'请求失败 '+res.status+'，请检查输入或权限')}
 return res.headers.get('content-type')?.includes('audio/')?res.blob():res.json()
}
async function refresh(){
 const n=session
 const [s,v,j]=await Promise.all(['system/status','voices','tts/tasks'].map(p=>api(p)))
 const k=s.admin?await api('keys'):[]
 if(n!==session)return
 status.value=s;voices.value=v;jobs.value=j;keys.value=k
 if(!ready.value.some(x=>x.voice_id===id.value))id.value=ready.value[0]?.voice_id||''
}
async function act(fn){
 if(busy.value)return
 busy.value=true
 try{await fn();await refresh()}catch(e){if(e instanceof Error)ElMessage.error(e.message)}
 finally{busy.value=false}
}
setInterval(()=>{if(status.value&&!busy.value)refresh().catch(()=>{status.value=null})},4000)
function speech(){return act(async()=>{
 await api('tts/tasks','POST',{voice_id:id.value,text:text.value,speed:speed.value,volume:volume.value})
 tab.value=2;ElMessage.success('任务已提交')
})}
function upload(form){return act(async()=>{
 const data=new FormData(form)
 if(file.value)data.set('audio',file.value,'record.webm')
 if(!data.get('audio')?.size)throw Error('请选择录音')
 await api('voices/clone','POST',data);form.reset();file.value=null;ElMessage.success('音色已提交，可在任务中查看进度')
})}
async function record(){
 if(rec.value){recorder.stop();return}
 try{
 if(!window.MediaRecorder||!navigator.mediaDevices)throw Error('在线录音需要 HTTPS 或 localhost')
 const stream=await navigator.mediaDevices.getUserMedia({audio:true})
 const r=new MediaRecorder(stream);recorder=r
 r.ondataavailable=e=>file.value=e.data
 r.onstop=()=>{stream.getTracks().forEach(t=>t.stop());rec.value=false}
 r.start();rec.value=true;setTimeout(()=>{if(r.state==='recording')r.stop()},29000)
 }catch(e){ElMessage.error(e.message)}
}
function play(path,save=false){return act(async()=>{
 const blob=await api(path.replace('/api/v1/',''))
 const link=URL.createObjectURL(blob)
 if(save){const a=document.createElement('a');a.href=link;a.download=path.split('/').pop();a.click();setTimeout(()=>URL.revokeObjectURL(link),60000)}
 else{URL.revokeObjectURL(url.value);url.value=link}
})}
function del(path){return act(async()=>{await ElMessageBox.confirm('确定执行此操作吗？','请确认');await api(path,'DELETE')})}
function edit(v){return act(async()=>{
 const {value}=await ElMessageBox.prompt(v?'修改音色名称':'输入密钥备注','名称',{inputValue:v?.name||'',inputPattern:/\S/})
 const data=new FormData();data.set('name',value)
 const out=await api(v?'voices/'+v.voice_id:'keys',v?'PATCH':'POST',data)
 if(!v)await ElMessageBox.alert(out.token,'请复制密钥，仅显示一次')
})}
return {token,status,tab,voices,jobs,keys,id,text,speed,volume,busy,url,rec,file,ready,labels,login:()=>act(async()=>{}),logout:()=>location.reload(),speech,upload,record,play,del,edit}
}}).mount('#app')
