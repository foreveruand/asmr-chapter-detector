const $ = id => document.getElementById(id);
let state = {segments: [], videos: [], profiles: []}, selected = null;
let videoId = Number(localStorage.getItem('review-video')) || null, filter = ['pending','reviewed','all'].includes(localStorage.getItem('review-filter')) ? localStorage.getItem('review-filter') : 'pending', page = Math.max(0,Number(localStorage.getItem('review-page')) || 0), segmentTotal = 0, requestId = 0;
const reviews = {pending:'待复核',correct:'正确',false_positive:'误报',uncertain:'不确定',missed:'人工补漏'};
const kinds = {start_boundary:'起点候选',ocr_end:'OCR 结束候选',impact:'声音候选',manual:'人工标记'};
const featureNames=['音量 (dBFS)','音量波动 (dB)','左右声道音量差 (dB)','左右声道相关性','频谱质心 (Hz)','高频能量比例','频谱平坦度','静音比例'];
let sampleProfile=null, samplePage=0, sampleTotal=0, sampleRequest=0;
const filename = path => (path || '').split('/').pop();
$('files').multiple=true;$('files').size=8;
function renderTasks(data){
  $('videos').replaceChildren();
  const names={queued:'排队中',running:'分析中',paused:'已暂停',cancelling:'正在取消',cancelled:'已取消',done:'已完成',failed:'失败'};
  const queued=data.videos.filter(v=>v.status==='queued').sort((a,b)=>a.queue_order-b.queue_order);
  [...queued,...data.videos.filter(v=>v.status!=='queued')].forEach(v=>{
    const row=document.createElement('div'),line=document.createElement('div');row.className='row';
    const percent=v.duration ? Math.min(99,Math.floor(100*v.progress_seconds/v.duration)) : null;
    const active=(data.history||[]).find(h=>h.video_id===v.id&&h.status==='running');
    const ocr=v.ocr_frames!=null;
    const eta=!ocr&&active&&v.status==='running'&&v.progress_seconds>0&&v.duration>v.progress_seconds?(Date.now()/1000-active.started)*(v.duration-v.progress_seconds)/v.progress_seconds:null;
    text(line,`${filename(v.path)} · ${names[v.status]||v.status}${ocr?` · OCR 已检查 ${v.ocr_frames} 帧`:` · 已处理 ${formatTime(v.progress_seconds)}${v.status==='done'?' · 100%':percent===null?' · 总时长未知':` · ${percent}%`}`}${eta===null?'':` · 粗略剩余 ${formatTime(eta)}（含暂停时间）`}${v.error?' · '+v.error:''}`);row.append(line);
    const controls=v.status==='paused'?[['resume','继续'],['cancel','取消']]:['running','queued'].includes(v.status)?[['pause','暂停'],['cancel','取消']]:[];
    controls.forEach(([command,label])=>{const button=document.createElement('button');text(button,label);button.onclick=()=>action(async()=>{if(command==='cancel'&&!confirm('取消此检测任务？已保存的标注不会删除。'))return;await api('/api/task-control',{id:v.id,command});await refreshTasks()});row.append(button)});
    if(['failed','cancelled'].includes(v.status)){const retry=document.createElement('button');text(retry,'重试');retry.onclick=()=>action(async()=>{await api('/api/task-retry',{id:v.id});await refreshTasks()});row.append(retry)}
    if(v.status==='queued'){[['up','上移'],['down','下移']].forEach(([direction,label])=>{const button=document.createElement('button');text(button,label);button.onclick=()=>action(async()=>{await api('/api/task-order',{id:v.id,direction});await refreshTasks()});row.append(button)})}
    $('videos').append(row);
  });
  const history=$('task-history'),features=$('feature-history');history.replaceChildren();features.replaceChildren();
  (data.history||[]).forEach(h=>{const line=document.createElement('div');line.className='row';text(line,`${filename(h.path)} · ${names[h.status]||h.status} · ${new Date(h.started*1000).toLocaleString()} · ${h.finished?Math.round(h.finished-h.started)+' 秒':'进行中'}${h.error?' · '+h.error:''}`);history.append(line)});
  (data.features||[]).forEach(f=>{const line=document.createElement('div');line.className='row';text(line,`${filename(f.path)} · 片段 ${f.segment_id} · ${names[f.status]||f.status} · ${f.completed}/${f.total}${f.error?' · '+f.error:''}`);features.append(line)});
  if(!history.children.length)text(history,'暂无任务记录');if(!features.children.length)text(features,'暂无特征提取任务');
}
let currentLogs=[];
function renderServiceLogs(){const target=$('service-log'),levels={DEBUG:10,INFO:20,WARNING:30,ERROR:40,CRITICAL:50},minimum=levels[$('log-level').value];target.replaceChildren();currentLogs.slice().reverse().filter(e=>(levels[e.level]??20)>=minimum).forEach(e=>{const line=document.createElement('div');line.className='row';text(line,`${new Date(e.time*1000).toLocaleString()} · ${e.level} · ${e.message}`);target.append(line)});if(!target.children.length)text(target,'没有符合等级的日志')}
function renderLogs(data){const target=$('event-log');target.replaceChildren();(data.events||[]).slice().reverse().forEach(e=>{const line=document.createElement('div');line.className='row';text(line,`${new Date(e.time*1000).toLocaleString()} · ${e.message}`);target.append(line)});if(!target.children.length)text(target,'暂无运行事件');currentLogs=data.logs||[];renderServiceLogs()}
async function refreshTasks(){const data=await api('/api/state');renderTasks(data);renderLogs(data);return data}
function curveChart(name, points, xLabel, connect=true){
  const ns='http://www.w3.org/2000/svg',card=document.createElement('div'),title=document.createElement('strong'),svg=document.createElementNS(ns,'svg'),summary=document.createElement('div');
  card.className='curve-card';text(title,name);svg.setAttribute('viewBox','0 0 600 175');svg.setAttribute('role','img');svg.setAttribute('aria-label',`${name}，${points.length} 个采样点`);
  const minX=points[0].x,maxX=points[points.length-1].x,values=points.map(p=>p.y),min=Math.min(...values),max=Math.max(...values),pad=max===min?Math.max(Math.abs(min)*.05,1):(max-min)*.08,lo=min-pad,hi=max+pad;
  const coords=points.map(p=>({x:minX===maxX?315:55+(p.x-minX)/(maxX-minX)*525,y:125-(p.y-lo)/(hi-lo)*105}));
  for(let i=0;i<3;i++){const y=20+i*52.5,line=document.createElementNS(ns,'line'),label=document.createElementNS(ns,'text');line.setAttribute('x1','55');line.setAttribute('x2','580');line.setAttribute('y1',y);line.setAttribute('y2',y);line.setAttribute('class','curve-grid');label.setAttribute('x','48');label.setAttribute('y',y+4);label.setAttribute('text-anchor','end');label.setAttribute('class','curve-label');label.textContent=Number((hi-(hi-lo)*i/2).toFixed(2));svg.append(line,label)}
  if(connect&&coords.length>1){const area=document.createElementNS(ns,'polygon'),line=document.createElementNS(ns,'polyline');area.setAttribute('points',`55,125 ${coords.map(p=>`${p.x},${p.y}`).join(' ')} 580,125`);area.setAttribute('class','curve-area');line.setAttribute('points',coords.map(p=>`${p.x},${p.y}`).join(' '));line.setAttribute('class','curve-line');svg.append(area,line)}
  (coords.length<=10?coords:[coords[coords.length-1]]).forEach(p=>{const dot=document.createElementNS(ns,'circle');dot.setAttribute('cx',p.x);dot.setAttribute('cy',p.y);dot.setAttribute('r','3');dot.setAttribute('class','curve-dot');svg.append(dot)});
  const labels=minX===maxX?[{x:minX,pos:315}]:[{x:minX,pos:55},{x:(minX+maxX)/2,pos:317.5},{x:maxX,pos:580}];labels.forEach(({x,pos},i)=>{const label=document.createElementNS(ns,'text');label.setAttribute('x',pos);label.setAttribute('y','151');label.setAttribute('text-anchor',labels.length===1?'middle':i===0?'start':i===2?'end':'middle');label.setAttribute('class','curve-label');label.textContent=xLabel(x);svg.append(label)});
  summary.className='muted';text(summary,`最小 ${Number(min.toFixed(3))} · 最大 ${Number(max.toFixed(3))} · ${points.length} 个采样点`);card.append(title,svg,summary);return card;
}
function formatTime(value) {
  const n=Number(value); if(!Number.isFinite(n) || n<0) return '';
  const whole=Math.floor(n);
  return `${String(Math.floor(whole/3600)).padStart(2,'0')}:${String(Math.floor(whole/60)%60).padStart(2,'0')}:${String(whole%60).padStart(2,'0')}`;
}
function parseTime(value) {
  value=value.trim(); let match;
  if ((match=value.match(/^(\d{1,3}):(\d{2}):(\d{2}(?:\.\d{1,12})?)$/)) || (match=value.match(/^(\d{2,3})(\d{2})(\d{2}(?:\.\d{1,12})?)$/))) {
    const h=Number(match[1]), m=Number(match[2]), s=Number(match[3]);
    if(m<60 && s<60 && h*3600+m*60+s<=864000) return h*3600+m*60+s;
  }
  throw Error('时间格式无效，请输入 HH:mm:ss 或 HHmmss');
}
['start','end','manual-start','manual-end'].forEach(id=>$(id).addEventListener('blur',()=>{if($(id).value.trim())try{$(id).value=formatTime(parseTime($(id).value))}catch{}}));
const settingsCard=$('settings-save').parentElement;
const extra=document.createElement('div');
settingsCard.insertBefore(extra,$('settings-save'));
const subdirectoriesLabel=document.createElement('label'), subdirectories=document.createElement('input');
subdirectories.id='scan-subdirectories';subdirectories.type='checkbox';subdirectoriesLabel.append(subdirectories,' 扫描子文件夹');extra.append(subdirectoriesLabel);
settingsCard.querySelector('p').textContent='最多遍历 500 个目录、2000 个文件；最近 120 秒有修改的文件暂不分析。';
function settingsField(id, title, type='text', placeholder='', parent=extra) {const l=document.createElement('label');l.textContent=title;const input=document.createElement('input');input.id=id;input.type=type;input.placeholder=placeholder;l.append(input);parent.append(l);}
settingsField('temp-dir','录制临时目录（可选）');
settingsField('ffmpeg','FFmpeg 路径（留空使用内置）');
settingsField('review-threshold','音频待复核距离上限（实验性，越小越严格）','number');
$('review-threshold').min='0';$('review-threshold').max='100';$('review-threshold').step='0.1';
settingsField('merge-gap','相同节目合并容忍时间（秒）','number');
settingsField('feature-min-seconds','短样本扩展采样时长（秒，0–300）','number');
$('merge-gap').min='0';$('merge-gap').max='3600';$('merge-gap').step='1';
const audioNote=document.createElement('p');audioNote.className='muted';audioNote.textContent='音频节目识别需要同主播其他录播的已确认正样本。距离不是准确率；修改参数后需重新扫描。';extra.append(audioNote);
settingsField('webdav-url','WebDAV HTTPS 目录地址','text','',$('webdav-settings'));
settingsField('webdav-user','WebDAV 用户名','text','',$('webdav-settings'));
settingsField('webdav-password','WebDAV 密码（留空保留已有值）','password','',$('webdav-settings'));
settingsField('emby-url','Emby 地址（用于刷新）','text','',$('emby-settings'));
settingsField('emby-db','Emby 数据库路径','text','',$('emby-settings'));
settingsField('emby-token','Emby Token（留空保留已有值）','password','',$('emby-settings'));
settingsField('emby-threshold','待复核项写入距离上限（越小越严格，非准确率）','number','',$('emby-settings'));
$('emby-threshold').min='0';$('emby-threshold').max='100';$('emby-threshold').step='0.1';
const autoLabel=document.createElement('label'), autoInput=document.createElement('input');autoInput.type='checkbox';autoInput.id='emby-auto';autoLabel.append(autoInput,' 扫描后自动写入 Emby 章节（实验性）');$('emby-settings').append(autoLabel);
const secretNote=document.createElement('p');secretNote.className='muted';secretNote.textContent='凭据以本地文件权限 0600 保存，不包含在备份中；请只通过可信加密网络访问此页面。';$('emby-settings').append(secretNote);
const ocrEnabledLabel=document.createElement('label'),ocrEnabled=document.createElement('input');ocrEnabled.type='checkbox';ocrEnabled.id='ocr-enabled';ocrEnabledLabel.append(ocrEnabled,' 启用 OCR 结束候选（需安装 OCR 依赖）');$('ocr-weak').parentElement.after(ocrEnabledLabel);
const ocrStepLabel=document.createElement('label'),ocrStep=document.createElement('input');ocrStep.type='number';ocrStep.min='5';ocrStep.max='600';ocrStep.step='1';ocrStep.value='60';ocrStepLabel.append('OCR 粗扫间隔（秒，5–600）',ocrStep);ocrEnabledLabel.after(ocrStepLabel);
$('audio-mode').querySelector('option[value="stereo_balance"]').textContent='声道平衡变化（Web 扫描不启用）';
$('profile-save').nextElementSibling.textContent='Web 音频起点候选需要已确认起点特征；声道平衡策略不使用特征库，Web 扫描会跳过。OCR 不依赖起点，片尾未命中时会扫描全片，长录播可能耗时较长；粗扫间隔越大越快但可能漏掉短暂画面。候选均须人工复核。';
const text = (el, value) => { el.textContent = value == null ? '' : String(value); };
const timelineCard=document.createElement('div'), timelineTitle=document.createElement('h3'), timelineNote=document.createElement('p'), timeline=document.createElement('div'), timelineExport=document.createElement('a');
timelineCard.className='card';timelineTitle.textContent='节目时间线';timelineNote.className='muted';timeline.className='timeline';timelineExport.className='button';timelineExport.textContent='导出当前录播标注';timelineCard.append(timelineTitle,timelineNote,timeline,timelineExport);document.querySelector('#review .columns').before(timelineCard);
const previewButton=document.createElement('button'), writeButton=document.createElement('button'), chapterPreview=document.createElement('pre');previewButton.textContent='预览 Emby 章节';writeButton.textContent='写入 Emby';timelineCard.append(previewButton,writeButton,chapterPreview);
previewButton.onclick=()=>action(async()=>{if(!videoId)throw Error('请先选择录播');const result=await api('/api/emby-preview',{video_id:videoId});chapterPreview.textContent=JSON.stringify(result,null,2)});
writeButton.onclick=()=>action(async()=>{if(!videoId)throw Error('请先选择录播');if(!confirm('将替换该录播的全部 Emby 章节且不备份，是否继续？'))return;const result=await api('/api/emby-write',{video_id:videoId});chapterPreview.textContent=JSON.stringify(result,null,2);notify(result.refresh)});
let timelineRequest=0;
function renderTimeline(segments, truncated){
  timeline.replaceChildren();
  const extent=Math.max(1,...segments.map(s=>s.end));
  text(timelineNote,`按标注最晚结束时间 ${formatTime(extent)} 缩放，并非录播总时长；实线为人工确认，虚线为候选或未确认。点击片段试听和编辑。${truncated?'仅显示前 5000 条。':''}`);
  if(!segments.length){text(timeline,'暂无标注或候选');return}
  const lanes=[];
  segments.forEach(s=>{let lane=lanes.find(x=>x.end<=s.start);if(!lane){lane={end:0,items:[]};lanes.push(lane)}lane.items.push(s);lane.end=s.end});
  lanes.forEach(lane=>{const row=document.createElement('div');row.className='timeline-lane';lane.items.forEach(s=>{const b=document.createElement('button'),label=s.label || kinds[s.kind] || '候选';let hash=0;for(const ch of label)hash=(hash*31+ch.codePointAt(0))%360;b.className='timeline-item '+(['correct','missed'].includes(s.review)?'confirmed':'unconfirmed');b.style.left=(100*s.start/extent)+'%';b.style.width=Math.max(.4,100*(s.end-s.start)/extent)+'%';b.style.backgroundColor=`hsl(${hash} 42% 42%)`;b.title=`${label} · ${reviews[s.review] || s.review} · ${formatTime(s.start)} – ${formatTime(s.end)}`;b.setAttribute('aria-label',b.title);b.onclick=()=>selectSegment(s);row.append(b)});timeline.append(row)});
}
async function loadTimeline(){const id=videoId,token=++timelineRequest;timelineExport.hidden=!id;if(!id){timelineExport.removeAttribute('href');renderTimeline([],false);return}timelineExport.href=`/api/annotations-export?video_id=${id}`;const result=await api(`/api/timeline?video_id=${id}`);if(token===timelineRequest&&id===videoId)renderTimeline(result.segments,result.truncated)}
function notify(message) { text($('message'), message); }
async function api(path, data, binary = false) {
  const options = data === undefined ? {} : {method:'POST', headers:{'X-ASMR-Request':'1', 'Content-Type':binary ? 'application/zip' : 'application/json'}, body:binary ? data : JSON.stringify(data)};
  const response = await fetch(path, options); const value = await response.json();
  if (!response.ok) throw new Error(value.error || '请求失败'); return value;
}
async function action(fn) { try { notify(''); await fn(); } catch (e) { notify(e.message); } }
document.querySelectorAll('[data-page]').forEach(button => button.onclick = () => {
  document.querySelectorAll('[data-page],.page').forEach(x=>x.classList.remove('active'));
  button.classList.add('active'); $(button.dataset.page).classList.add('active');
  text($('title'), button.textContent);
});
function option(select, value, name) { const el = document.createElement('option'); el.value=value; text(el,name); select.append(el); }
function selectSegment(segment) {
  selected=segment; localStorage.setItem('review-segment',String(segment.id)); text($('segment-info'), `${segment.profile || '未匹配主播'} · ${filename(segment.path)} · ${segment.kind==='start_boundary'||segment.label==='ASMR正式开始'?'特殊时间点（开始时间）':kinds[segment.kind] || '节目区间'}`);
  text($('position'), reviews[segment.review] || segment.review);
  let suggestedLabel='';try { suggestedLabel=JSON.parse(segment.suggestion || '{}').nearest_label || ''; } catch {}
  $('start').value=formatTime(segment.start); $('end').value=formatTime(segment.end); $('label').value=segment.label || (segment.kind==='start_boundary' ? 'ASMR正式开始' : suggestedLabel); $('note').value=segment.note;
  $('audio').src=`/api/audio?id=${segment.id}`;
  let hint='暂无相似样本'; if(segment.suggestion) { try {const s=JSON.parse(segment.suggestion),m=s.matches;hint=s.notice|| (m?['positive','negative'].filter(k=>m[k]).map(k=>`${k==='positive'?'正确样本':'误报样本'}：${m[k].label || '未分类'} · 距离 ${Number(m[k].distance).toFixed(3)}`).join('；')+ '（距离非概率）':`最近样本：${s.nearest_label || '未分类'} · ${s.nearest_review || '已确认样本'} · 距离 ${s.distance}（非概率）`);} catch {} }
  text($('suggestion'), segment.kind==='ocr_end' ? `${hint}；仅用于结束章节，不参与音频特征学习或匹配` : hint);
  let details=$('merge-details');if(!details){details=document.createElement('details');details.id='merge-details';details.className='muted';$('suggestion').after(details)}details.replaceChildren();details.open=false;details.hidden=true;
  try {const parts=JSON.parse(segment.suggestion || '{}').parts;if(Array.isArray(parts)&&parts.length>1){const summary=document.createElement('summary'),body=document.createElement('div');text(summary,`合并详情（${parts.length} 个片段）`);text(body,parts.map(p=>`${formatTime(p.start)}–${formatTime(p.end)} ${p.label}`).join('、'));details.append(summary,body);details.hidden=false}} catch {}
  renderSegments();
}
$('evidence-open').onclick=()=>action(async()=>{if(!selected)throw Error('请先选择片段');const id=selected.id, chart=$('evidence-chart');text(chart,'正在分析，请稍候…');$('evidence-dialog').showModal();try{const data=await api('/api/evidence?id='+id);if(!selected || selected.id!==id || !$('evidence-dialog').open)return;if(!Array.isArray(data.timeline))throw Error('服务版本过旧，请重启服务后重试');chart.replaceChildren();featureNames.forEach((name,i)=>{const points=data.timeline.filter(p=>Number.isFinite(p.offset)&&Number.isFinite(p.features?.[i])).map(p=>({x:p.offset,y:p.features[i]}));if(points.length)chart.append(curveChart(name,points,x=>`${x>0?'+':''}${x} 秒`))})}catch(e){text(chart,'分析失败：'+e.message)}});
$('evidence-close').onclick=()=>$('evidence-dialog').close();
function renderSegments(){
  $('segments').replaceChildren(); state.segments.forEach(segment=>{const b=document.createElement('button'), title=document.createElement('strong'), detail=document.createElement('span');b.className='item'+(selected?.id===segment.id?' active':'');text(title,`${formatTime(segment.start)} – ${formatTime(segment.end)}`);text(detail,`${kinds[segment.kind] || '候选片段'} · ${reviews[segment.review] || segment.review}${segment.label?' · '+segment.label:''}`);detail.className='status status-'+segment.review;b.append(title,detail);b.onclick=()=>selectSegment(segment);$('segments').append(b)});
  if(!state.segments.length)text($('segments'),'没有符合条件的片段');
  text($('page-info'),`${segmentTotal ? page+1 : 0} / ${Math.ceil(segmentTotal/100)}`);$('prev-page').disabled=page===0;$('next-page').disabled=(page+1)*100>=segmentTotal;
}
async function loadSegments(restore=false){
  localStorage.setItem('review-page',String(page));const token=++requestId;if(!videoId){state.segments=[];segmentTotal=0;renderSegments();await loadTimeline();return}
  const result=await api(`/api/segments?video_id=${videoId}&status=${filter}&page=${page}`);if(token!==requestId)return;
  segmentTotal=result.total;if(page>0 && page*100>=segmentTotal){page=Math.max(0,Math.ceil(segmentTotal/100)-1);return loadSegments(restore)}
  state.segments=result.segments;
  let target=state.segments.find(x=>x.id===selected?.id);
  if(!target && restore) target=state.segments.find(x=>x.id===Number(localStorage.getItem('review-segment')));
  if(target || state.segments.length)selectSegment(target || state.segments[0]);else{selected=null;$('audio').removeAttribute('src');$('audio').load();text($('position'),'无片段');text($('segment-info'),'当前列表没有片段');renderSegments()}
  await loadTimeline();
}
function render() {
  text($('pending'),state.videos.reduce((n,v)=>n+v.pending_count,0));text($('reviewed'),state.videos.reduce((n,v)=>n+v.reviewed_count,0));text($('total'),state.videos.length);
  if(!state.videos.some(v=>v.id===videoId))videoId=state.videos[0]?.id || null;
  bulkButton.disabled=!(state.videos.find(v=>v.id===videoId)?.pending_count);undoButton.disabled=!localStorage.getItem('review-batch-'+videoId);
  chapterPreview.textContent=state.emby_results?.find(r=>r.video_id===videoId)?.message || '尚无写入记录';
  $('recordings').replaceChildren();state.videos.forEach(v=>{const b=document.createElement('button'), name=document.createElement('strong'), meta=document.createElement('span');b.className='item'+(v.id===videoId?' active':'');text(name,filename(v.path));text(meta,`${v.profile || '未匹配主播'} · 待复核 ${v.pending_count} · 已复核 ${v.reviewed_count}`);b.append(name,meta);b.onclick=()=>action(async()=>{videoId=v.id;localStorage.setItem('review-video',String(videoId));selected=null;page=0;render();await loadSegments()});$('recordings').append(b)});
  $('profile-list').replaceChildren(); state.profiles.forEach(p=>{const row=document.createElement('div');row.className='row';const label=document.createElement('span');text(label,`${p.platform} / ${p.name} · ${p.samples} 条特征样本`);const view=document.createElement('button');text(view,'查看样本');view.onclick=()=>action(async()=>{sampleProfile=p;samplePage=0;await loadSamples()});const edit=document.createElement('button');text(edit,'编辑');edit.onclick=()=>{let c={};try{c=JSON.parse(p.config)}catch{};$('platform').value=p.platform;$('profile-name').value=p.name;$('ocr-strong').value=(c.ocr?.strong_keywords||[]).join(',');$('ocr-weak').value=(c.ocr?.weak_keywords||[]).join(',');ocrEnabled.checked=c.ocr?.enabled===true;ocrStep.value=c.ocr?.coarse_step??60;$('audio-mode').value=c.audio_start_mode||''};row.append(label,' ',view,' ',edit);$('profile-list').append(row)});
  renderTasks(state);renderLogs(state); $('manual-video').replaceChildren(); state.videos.forEach(v=>option($('manual-video'),v.id,filename(v.path)));$('manual-video').value=String(videoId || '');
  $('watch-dir').value=state.settings.watch_dir;$('mode').value=state.settings.mode;$('schedule').value=state.settings.schedule;$('scan-subdirectories').checked=state.settings.scan_subdirectories;
  $('temp-dir').value=state.settings.temp_dir;$('ffmpeg').value=state.settings.ffmpeg;$('webdav-url').value=state.settings.webdav_url;$('webdav-user').value=state.settings.webdav_user;$('emby-url').value=state.settings.emby_url;$('emby-db').value=state.settings.emby_db;
  $('emby-auto').checked=state.settings.emby_auto;$('emby-threshold').value=state.settings.emby_threshold;$('review-threshold').value=state.settings.review_threshold;$('merge-gap').value=state.settings.merge_gap;$('feature-min-seconds').value=state.settings.feature_min_seconds;document.querySelector('header .pill').textContent=state.auto_emby;
  $('webdav-password').placeholder=state.secret_status.webdav_password?'已配置；留空保留':'尚未配置';$('emby-token').placeholder=state.secret_status.emby_token?'已配置；留空保留':'尚未配置';
}
async function refresh(restore=false){state=await api('/api/state');render();await loadSegments(restore)}
const bulkButton=document.createElement('button'),undoButton=document.createElement('button');
bulkButton.type=undoButton.type='button';bulkButton.textContent='当前录播全部待复核标为误报';undoButton.textContent='撤销上次批量误报';
$('recordings').before(bulkButton,undoButton);
bulkButton.onclick=()=>action(async()=>{const video=state.videos.find(v=>v.id===videoId);if(!video?.pending_count)return;if(!confirm(`确定将当前录播的 ${video.pending_count} 条待复核全部标为误报？跨所有分页，不会提取误报特征。`))return;bulkButton.disabled=true;try{const result=await api('/api/review-batch',{video_id:video.id,count:video.pending_count});localStorage.setItem('review-batch-'+video.id,result.batch);selected=null;await refresh();notify(`已批量标记 ${result.count} 条，可撤销`)}finally{bulkButton.disabled=!(state.videos.find(v=>v.id===videoId)?.pending_count)}});
undoButton.onclick=()=>action(async()=>{const id=videoId,batch=localStorage.getItem('review-batch-'+id);if(!batch)return;if(!confirm('撤销当前录播上次批量误报？之后单独修改过的标注会保留。'))return;undoButton.disabled=true;try{const result=await api('/api/review-batch-undo',{video_id:id,batch});localStorage.removeItem('review-batch-'+id);selected=null;await refresh();notify(`已撤销 ${result.count} 条批量标记`)}finally{undoButton.disabled=!localStorage.getItem('review-batch-'+videoId)}});
async function loadSamples(){
  const profile=sampleProfile,token=++sampleRequest;if(!profile)return;
  const result=await api(`/api/profile-samples?profile_id=${profile.id}&page=${samplePage}`);if(token!==sampleRequest)return;
  sampleTotal=result.total;if(samplePage>0 && samplePage*25>=sampleTotal){samplePage=Math.max(0,Math.ceil(sampleTotal/25)-1);return loadSamples()}
  $('sample-card').hidden=false;text($('sample-title'),`${profile.name} · 声学特征样本（${sampleTotal}）`);$('sample-list').replaceChildren();
  result.samples.forEach(sample=>{const row=document.createElement('div'), info=document.createElement('div'), title=document.createElement('strong'), details=document.createElement('div'), actions=document.createElement('div'), view=document.createElement('button'), remove=document.createElement('button');row.className='sample-row';text(title,filename(sample.path));text(details,`${formatTime(sample.start)} – ${formatTime(sample.end)} · ${sample.label || '未分类'} · ${reviews[sample.review] || sample.review} · ${sample.features?'片段特征':''}${sample.features&&sample.boundary?' / ':''}${sample.boundary?'起点特征':''}`);details.className='muted';info.append(title,details);actions.className='sample-actions';text(view,'查看特征');view.onclick=()=>showSample(sample);text(remove,'删除特征');remove.className='danger';remove.onclick=()=>action(async()=>{if(!confirm(`确定删除“${filename(sample.path)}” ${formatTime(sample.start)} 的声学特征及起点特征？录播和复核标注会保留。`))return;remove.disabled=true;try{await api('/api/profile-sample-delete',{id:sample.id,profile_id:profile.id,revision:sample.feature_revision});await refresh();if(sampleProfile?.id===profile.id)await loadSamples();notify('特征已删除，录播和复核标注已保留')}finally{remove.disabled=false}});actions.append(view,remove);row.append(info,actions);$('sample-list').append(row)});
  if(!result.samples.length)text($('sample-list'),'该主播尚无声学特征样本');text($('sample-page'),`${sampleTotal ? samplePage+1 : 0} / ${Math.ceil(sampleTotal/25)}`);$('sample-prev').disabled=samplePage===0;$('sample-next').disabled=(samplePage+1)*25>=sampleTotal;
}
$('sample-prev').onclick=()=>action(async()=>{samplePage--;await loadSamples()});$('sample-next').onclick=()=>action(async()=>{samplePage++;await loadSamples()});$('sample-close').onclick=()=>$('sample-dialog').close();
function showSample(sample){
  const chart=$('sample-chart');chart.replaceChildren();text($('sample-info'),`${filename(sample.path)} · ${formatTime(sample.start)} – ${formatTime(sample.end)} · ${sample.label || '未分类'}`);
  const redo=document.createElement('button');text(redo,'重新提取此样本');redo.onclick=()=>action(async()=>{if(!confirm('使用当前采样设置重新提取此样本？原标记不变，提取完成前保留原特征。'))return;redo.disabled=true;try{await api('/api/profile-sample-reextract',{id:sample.id,profile_id:sampleProfile.id,revision:sample.feature_revision});$('sample-dialog').close();await refresh();await loadSamples();notify('已加入特征提取队列')}finally{redo.disabled=false}});chart.append(redo);
  let features=null,boundary=null;try{if(sample.features)features=JSON.parse(sample.features);if(sample.boundary)boundary=JSON.parse(sample.boundary)}catch{ text(chart,'特征数据无法解析');$('sample-dialog').showModal();return }
  const windows=Array.isArray(features)?[{offset:0,features}]:Array.isArray(features?.windows)?features.windows:[];
  if(windows.length){const heading=document.createElement('h4');text(heading,`片段特征（${windows.length} 个采样窗口，相对标记起点）`);chart.append(heading);featureNames.forEach((name,i)=>{const points=windows.filter(w=>Number.isFinite(w.offset)&&Array.isArray(w.features)&&Number.isFinite(w.features[i])).map(w=>({x:w.offset,y:w.features[i]})).sort((a,b)=>a.x-b.x);if(points.length)chart.append(curveChart(name,points,x=>(x<0?'-':'')+formatTime(Math.abs(x))))})}
  if(Array.isArray(boundary)&&boundary.length===24){const heading=document.createElement('h4'),note=document.createElement('p');text(heading,'起点特征：前后 60 秒中位数');text(note,'历史起点样本只保存前后两个中位数，没有逐秒数据；图中仅显示两个点，不推测中间走势。');note.className='muted';chart.append(heading,note);featureNames.forEach((name,i)=>{const before=Number(boundary[i]),after=Number(boundary[i+8]);if(Number.isFinite(before)&&Number.isFinite(after))chart.append(curveChart(name,[{x:0,y:before},{x:1,y:after}],x=>x===0?'前 60 秒':x===1?'后 60 秒':'',false))})}
  if(!chart.children.length)text(chart,'未找到可展示的特征数据');$('sample-dialog').showModal();
}
$('refresh-state').onclick=()=>action(refresh);
document.querySelectorAll('[data-filter]').forEach(b=>{b.classList.toggle('active',b.dataset.filter===filter);b.onclick=()=>action(async()=>{filter=b.dataset.filter;localStorage.setItem('review-filter',filter);page=0;selected=null;document.querySelectorAll('[data-filter]').forEach(x=>x.classList.toggle('active',x===b));await loadSegments()})});
$('prev-page').onclick=()=>action(async()=>{page--;selected=null;await loadSegments()});$('next-page').onclick=()=>action(async()=>{page++;selected=null;await loadSegments()});
document.querySelectorAll('.mark').forEach(b=>b.onclick=()=>action(async()=>{if(!selected)throw Error('请先选择片段');const start=$('start').value===formatTime(selected.start)?selected.start:parseTime($('start').value),end=$('end').value===formatTime(selected.end)?selected.end:parseTime($('end').value);if(start>=end)throw Error('结束时间必须晚于开始时间');const index=state.segments.findIndex(s=>s.id===selected.id), next=state.segments[index+1];document.querySelectorAll('.mark').forEach(x=>x.disabled=true);try{await api('/api/segment',{id:selected.id,start,end,label:$('label').value,note:$('note').value,review:b.dataset.value});selected=next || null;if(!next && (page+1)*100<segmentTotal && filter!=='pending')page++;await refresh()}finally{document.querySelectorAll('.mark').forEach(x=>x.disabled=false)}}));
$('manual-add').onclick=()=>action(async()=>{const start=parseTime($('manual-start').value),end=parseTime($('manual-end').value);if(start>=end)throw Error('结束时间必须晚于开始时间');await api('/api/segment',{video_id:$('manual-video').value,start,end,label:$('manual-label').value,note:$('manual-note').value,review:'missed'});notify('已添加标记，正在提取特征');await refresh()});
document.querySelectorAll('[data-seek]').forEach(b=>b.onclick=()=>{const audio=$('audio');if(selected && Number.isFinite(audio.duration))audio.currentTime=Math.max(0,Math.min(audio.duration,audio.currentTime+Number(b.dataset.seek)))});
document.querySelectorAll('[data-set-time]').forEach(b=>b.onclick=()=>action(async()=>{if(!selected || !Number.isFinite($('audio').duration))throw Error('请先加载试听音频');$(b.dataset.setTime).value=formatTime(Math.max(0,selected.start-5)+$('audio').currentTime)}));
function loopRange(){if(!selected || !Number.isFinite($('audio').duration))throw Error('请先加载试听音频');const offset=Math.max(0,selected.start-5),start=parseTime($('start').value)-offset,end=parseTime($('end').value)-offset;if(start<0 || end<=start || end>$('audio').duration)throw Error('循环区间必须完整位于试听范围内');return {start,end}}
$('loop').onchange=()=>{if($('loop').checked)try{loopRange()}catch(e){$('loop').checked=false;notify(e.message)}};
$('audio').addEventListener('timeupdate',()=>{if(!selected || !$('loop').checked)return;try{const {start,end}=loopRange(),a=$('audio');if(a.currentTime>=end || a.currentTime<start)a.currentTime=start}catch(e){$('loop').checked=false;notify(e.message)}});
document.addEventListener('keydown',e=>{if(e.ctrlKey||e.metaKey||e.altKey||e.repeat||$('evidence-dialog').open||!$('review').classList.contains('active')||e.target.closest('input,textarea,select,audio'))return;if(e.code==='Space'){if(e.target.closest('button,summary'))return;e.preventDefault();const a=$('audio');if(selected){if(a.paused)a.play().catch(()=>{});else a.pause()}}else if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();document.querySelector(`[data-seek="${e.key==='ArrowLeft'?'-5':'5'}"]`).click()}else if(['1','2','3'].includes(e.key)){e.preventDefault();document.querySelectorAll('.mark')[Number(e.key)-1].click()}});
async function saveSettings(page){
  const fields=page==='monitor'?{watch_dir:$('watch-dir').value,mode:$('mode').value,schedule:$('schedule').value,scan_subdirectories:$('scan-subdirectories').checked,temp_dir:$('temp-dir').value,ffmpeg:$('ffmpeg').value,review_threshold:$('review-threshold').value,merge_gap:$('merge-gap').value,feature_min_seconds:$('feature-min-seconds').value}:page==='emby'?{emby_url:$('emby-url').value,emby_db:$('emby-db').value,emby_token:$('emby-token').value,emby_auto:$('emby-auto').checked,emby_threshold:$('emby-threshold').value}:{webdav_url:$('webdav-url').value,webdav_user:$('webdav-user').value,webdav_password:$('webdav-password').value};
  await api('/api/settings',fields);
  const latest=await api('/api/state');state.settings=latest.settings;state.secret_status=latest.secret_status;
  if(page==='emby'){$('emby-token').value='';$('emby-token').placeholder=latest.secret_status.emby_token?'已配置；留空保留':'尚未配置';document.querySelector('header .pill').textContent=latest.auto_emby}
  if(page==='backup'){$('webdav-password').value='';$('webdav-password').placeholder=latest.secret_status.webdav_password?'已配置；留空保留':'尚未配置'}
  notify('当前页面设置已保存');
}
$('settings-save').onclick=()=>action(()=>saveSettings('monitor'));
document.querySelectorAll('.save-settings').forEach(button=>button.onclick=()=>action(()=>saveSettings(button.closest('.page').id)));
$('log-level').onchange=renderServiceLogs;
$('profile-save').onclick=()=>action(async()=>{const split=x=>x.split(',').map(s=>s.trim()).filter(Boolean);const step=Number(ocrStep.value);if(!ocrStep.value||!Number.isInteger(step)||step<5||step>600)throw Error('OCR 粗扫间隔须为 5 到 600 秒的整数');await api('/api/profile',{platform:$('platform').value,name:$('profile-name').value,config:{audio_start_mode:$('audio-mode').value||null,ocr:{enabled:ocrEnabled.checked,strong_keywords:split($('ocr-strong').value),weak_keywords:split($('ocr-weak').value),coarse_step:step}}});notify('配置已保存');await refresh()});
let filesRequest=0;
$('refresh-files').onclick=()=>action(async()=>{const token=++filesRequest, files=await api('/api/files');if(token!==filesRequest)return;$('files').replaceChildren();files.forEach(f=>option($('files'),f,f))});
$('scan').onclick=()=>action(async()=>{const files=Array.from($('files').selectedOptions,x=>x.value);if(!files.length)throw Error('请先选择文件');let added=0,failed=0;for(const file of files){try{await api('/api/scan',{file});added++}catch{failed++}}notify(`已提交 ${added} 个文件${failed?`，${failed} 个提交失败，请检查文件状态`:''}`);await refresh()});
$('webdav').onclick=()=>action(async()=>{if(!confirm('将包含本地标注与主播配置的备份上传至已配置的 WebDAV？'))return;const result=await api('/api/webdav',{});notify('上传完成：'+result.name)});
const davList=$('dav-list');
$('dav-refresh').onclick=()=>action(async()=>{const result=await api('/api/webdav-list');davList.replaceChildren();result.backups.forEach(name=>option(davList,name,name));notify(`远程备份 ${result.backups.length} 个`)});
$('dav-restore').onclick=()=>action(async()=>{if(!davList.value)throw Error('请先选择远程备份');if(!confirm('恢复将覆盖当前数据，先保存回退副本并关闭自动监测和自动写入。是否继续？'))return;await api('/api/webdav-restore',{name:davList.value});await refresh();notify('远程备份恢复完成')});
$('restore').onchange=()=>action(async()=>{const file=$('restore').files[0];if(!file||!confirm('恢复会覆盖当前数据，继续吗？'))return;await api('/api/restore',file,true);notify('恢复完成；恢复前数据已在服务器保留');await refresh()});
action(()=>refresh(true));
setInterval(()=>{if(!document.hidden)refreshTasks().catch(()=>{})},5000);
