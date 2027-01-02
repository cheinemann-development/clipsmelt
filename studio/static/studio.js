const { createApp } = Vue
createApp({
  data: () => ({
    tabs:['Übersicht','Kampagnen','Schnittplatz','Prüfbereich','Veröffentlichungen','Auswertung','Verbindungen'],tab:'Übersicht',
    lanes:{production:'Produktion',publication:'Veröffentlichung',submission:'Einreichung',payment:'Vergütung'},
    modes:{guided:'Begleitet',batch:'Stapelbetrieb',rule:'Regelbetrieb'},
    proofLabels:{ok:'Erfüllt',open:'Offen',due:'Fällig',later:'Später',fail:'Nicht erfüllt'},
    impacts:{render:'Bild muss neu gerendert werden',source:'Quelle, Sprache oder Länge prüfen',text:'Texte und Untertitel prüfen',proof:'Nur Nachweise, kein neuer Schnitt'},
    levels:{block:'Blockiert',check:'Prüfen',hint:'Hinweis'},kinds:{text:'Text',image:'Einzelbilder',audio:'Ton gewählter Stellen',recording:'Ton der ganzen Aufnahme'},
    stepNames:{recognition:'Ton erkennen',produce:'Clip erstellen',draft:'Texte entwerfen',check:'Text prüfen',edit:'Korrektur rendern',frames:'Bilder prüfen',evaluate:'Passagen bewerten',listen:'Erneut anhören',topics:'Themen suchen',refine:'Feinschnitt prüfen',audit:'Endprüfung'},
    stepStates:{done:'fertig',running:'läuft',failed:'fehlgeschlagen',paused:'pausiert',cancelled:'abgebrochen',interrupted:'unterbrochen'},
    decisions:{chosen:'Gewählt',left:'Gut, nicht gewählt',refused:'Abgelehnt',unrated:'Nicht bewertet'},
    cutKinds:{pause:'Pause',start:'Anfang',end:'Ende',filler:'Füllwort',fragment:'Wortrest',repeat:'Wiederholung'},
    fineModes:{off:'Aus',suggest:'Vorschläge prüfen',auto:'Sichere Kürzungen automatisch'},fineCut:'auto',
    report:null,reportKey:'',again:{low:0,high:0,count:1},taken:[],sourceAt:null,cutPlay:null,
    guides:false,picture:'',past:null,border:{start:0,end:0},autoFix:true,keepDays:0,sourceSize:0,aiCap:'',limitCurrency:'usd',aiForm:{enabled:false,allow:{},tasks:[]},
    zone:Intl.DateTimeFormat().resolvedOptions().timeZone,
    taskLabels:{unhalt:'Fortsetzen',unpause:'Fortsetzen',reconcile:'Abgleichen',resume:'Fortsetzen',submit:'Einreichen'},
    briefLine:0, termInput:'', aud:{languages:[],countries:''}, caption:null, captionSaved:'', wordAt:-1, shots:[], cutChoice:[], version:'', playhead:0,
    when:'', gap:60, picked:[], period:'all', lastTouch:0,
    autoVoice:true,speakerZoom:true,cache:true, editor:null, timed:false, logo:null, tagInput:'', renderTags:'',
    edits:{}, storageInput:'', exporting:false, saved:'', autoMetrics:localStorage.getItem('autoMetrics')==='yes', count:1, resetKey:0, useAI:true, hook:'', profile:'speech',whisper:'auto',
    s:{jobs:[],campaigns:[],local:{id:'local',name:'Lokaler Schnitt'}},
    cid:'local', online:false, selected:'', file:'', vis:'private', pending:false, draftTitle:'', draftDescription:'',
    error:'', phases:{preview:'Vorschau',waiting:'Wartet',failed:'Fehler',rendering:'In Arbeit',uploading:'Upload',
    uploaded:'Hochgeladen',submitted:'Eingereicht',uncertain:'Status unklar'}
  }),
  computed:{
    budget(){return this.s.ai_view?.budget},
    aiKey(){return JSON.stringify([this.s.ai_view?.enabled,this.s.ai_view?.allow,(this.s.ai_view?.tasks||[]).map(t=>[t.id,t.provider,t.model])])},
    framesOn(){return this.s.ai_view?.enabled&&this.s.ai_view.tasks.some(t=>t.id==='frames'&&t.provider!=='none')&&!this.job?.rules?.local_only},
    expectedClips(){return this.useCuts?this.chosen.length:this.count||10},
        // Units of the estimate: sound that is sent, transcript that is searched, rated passages, finished clips.
    wantedClips(){return this.expectedClips},
    talkMinutes(){return this.useCuts?0:60},
    ratedPassages(){return this.useCuts?this.chosen.length:Math.max(10,5*this.wantedClips)},
    sentMinutes(){return this.useCuts?this.audioLength/60:this.s.ai_view?.allow?.recording?this.talkMinutes:this.wantedClips*0.75},
    amounts(){return {minute:this.sentMinutes,talk:this.talkMinutes,candidate:this.ratedPassages,clip:this.wantedClips}},
    expected(){return Object.entries(this.s.ai_view?.units||{}).reduce((n,[id,u])=>n+(id==='refine'&&this.fineCut==='off'?0:u.micro*this.amounts[u.per]),0)},
    fineTarget(){
      const t=this.s.ai_view?.tasks.find(t=>t.id==='refine')
      if(!t||t.provider==='none')return ''
      return t.provider==='local'?'das lokale Modell auf diesem Rechner':(this.s.ai_view.enabled?'':'(Cloud aus) ')+t.provider+' · '+t.model
    },
    topicTask(){return this.s.ai_view?.tasks.find(t=>t.id==='topics')},
    selectTask(){return this.s.ai_view?.tasks.find(t=>t.id==='select')},
    wholeText(){return !this.useCuts&&this.useAI&&this.s.ai_view?.enabled&&!['local','none'].includes(this.topicTask?.provider)&&!this.active?.rules.local_only},
    releasedOnly(){return !!this.active?.rules.ranges_only},
    openReport(){return this.reportKey&&this.lastSource&&this.reportKey===this.reportOf(this.lastSource)?this.report:null},
    emptySearch(){return this.lastSource?.phase==='failed'&&this.lastSource.search&&!this.lastSource.search.chosen},
    sending(){const on=Object.keys(this.s.ai_view?.units||{}).filter(t=>(t!=='topics'||!this.useCuts)&&(t!=='refine'||this.fineCut!=='off'));return (this.s.ai_view?.tasks||[]).filter(t=>on.includes(t.id)).map(t=>t.sends)},
    revisionOf(){return this.past?.versions.find(v=>'rev:'+v.id===this.version)},
    active(){return this.s.profiles?.[this.cid]},
    ruleRows(){return this.s.rule_tables?.[this.proposal?'proposal':this.cid]?.rows||[]},
    unclear(){return this.s.rule_tables?.[this.proposal?'proposal':this.cid]?.unclear||[]},
    queue(){return this.jobs.filter(j=>['waiting','rendering','uploading'].includes(j.phase)).reverse()},
    planned(){return this.jobs.filter(j=>j.phase==='preview'&&j.release?.status==='planned').sort((a,b)=>a.release.at-b.release.at)},
    readyCount(){return this.jobs.filter(j=>j.phase==='preview'&&!j.demo&&!j.release&&!this.openPoints(j).length).length},
    counts(){
      const waiting=this.jobs.filter(j=>j.phase==='preview'&&!j.demo&&!j.release).length
      return {'Übersicht':(this.s.tasks||[]).filter(t=>t.level<2).length,'Prüfbereich':waiting}
    },
    lastSource(){return this.jobs.find(j=>j.wanted!==undefined&&!j.demo)},
    releases(){return this.s.jobs.filter(j=>j.video||j.phase==='uncertain'||j.release)},
    releasable(){
      return this.jobs.filter(j=>j.phase==='preview'&&!j.demo&&!j.release&&j.base_hash&&
        !(this.vis==='public'?this.s.blockers?.[j.id]||[]:this.privateBlockers(j)).length&&(!j.rules||this.reviewOf(j)))
    },
    publicBlockers(){return (this.s.blockers?.[this.job?.id]||[]).filter(b=>!this.privateBlockers(this.job).includes(b))},
    figures(){return this.s.figures?.[this.period]},
    results(){
      const since=this.period==='all'?0:this.s.now-Number(this.period)*86400
      return this.s.jobs.filter(j=>j.video&&j.requested==='public'&&j.sent>=since)
    },
    videoUrl(){return '/video/'+this.job.id+'?v='+(this.version.startsWith('rev:')?this.version+'&revision='+this.version.slice(4):this.version==='variant'?this.job.variant?.file+'&version=variant':this.job.fingerprint)},
    editKey(){return [this.job?.id,this.job?.base_hash].join('/')},
    captionChanged(){return !!this.caption&&JSON.stringify(this.caption)!==this.captionSaved},
    cutsChanged(){return [...this.cutChoice].sort().join()!==(this.job?.suggestions||[]).filter(c=>c.applied).map(c=>c.id).sort().join()},
    textChanged(){return this.job&&(this.draftTitle!==(this.job.title||'')||this.draftDescription!==(this.job.description||''))},
    proposal(){return this.s.proposal?.campaign===this.cid?this.s.proposal:null},
    spec(){return this.proposal||this.active},
    specKey(){return this.cid+'/'+(this.spec?.id||'')},
    dirty(){return !!this.editor&&(!!this.proposal||!!this.logo||JSON.stringify(this.editor.rules)!==JSON.stringify(this.normal(this.active?.rules))||JSON.stringify(this.editor.checked)!==JSON.stringify(this.active?.checked||[])||this.editor.offset!==this.active?.offset)},
    chosen(){return this.editor?.ranges.filter(r=>r.selected)||[]},
    useCuts(){return this.timed&&this.chosen.length>0},
    audioLength(){return this.chosen.reduce((sum,c)=>sum+this.lengthOf(c),0)},
    cutError(){
      if(!this.timed||!this.editor)return ''
      if(this.chosen.length>10)return 'Höchstens 10 Ausschnitte wählen.'
      if(this.chosen.some(row=>!this.validCut(row)))return 'Markierte Zeiten korrigieren oder abwählen.'
      if(this.chosen.some(row=>this.overlap(row)))return 'Die Auswahl enthält Überschneidungen.'
      return ''
    },
    manual(){return this.requiresManual(this.job)},
    checks(){
      const j=this.job
      if(!j)return []
      return [...new Set([...(this.s.checks?.[j?.id]||[]), ...(j?.audit?.errors||[]),
        ...(j?.rules&&!j.audit_required?['Ältere Vorschau ohne MP4-Prüfung. Bitte neu schneiden.']:[])])]
    },
    top(){return this.s.campaigns.find(c=>c.kind==='cpm'&&c.rate?.currency==='usd')},
    jobs(){return this.s.jobs.filter(j=>!j.removed)},
    draftKey(){return [this.job?.id,this.job?.phase,this.job?.revision].join('/')},
    hookKey(){return [this.job?.id,this.job?.fingerprint,this.job?.revision].join('/')},
    changedHook(){return this.hook.trim()!==(this.job?.hook||'')},
    own(){return this.job?.campaign.id==='local'},
    legacy(){return this.own&&!this.job?.base_hash},
    missingPrefix(){
      const prefix=(this.job?.prefix??this.job?.description??'').trim()
      return !this.own&&prefix&&this.draftDescription!==prefix&&!this.draftDescription.startsWith(prefix+'\n')
    },
    reviewed(){
      const r=this.job?.copy_review
      return r&&!!r.text&&r.title===this.draftTitle&&r.description===this.draftDescription&&r.hook===this.hook.trim()&&!this.changedHook
    },
    batch(){return this.job?.batch?this.jobs.filter(j=>j.batch===this.job.batch):[]},
    publicJobs(){return this.s.jobs.filter(j=>j.video&&j.requested==='public'&&j.owner===this.s.channel?.id)},
    job(){if(this.selected==='blank')return null;return this.jobs.find(j=>j.id===this.selected)||this.jobs[0]},
    busy(){return this.exporting||!this.s.token||this.pending||!!this.s.busy},
    campaign(){return this.s.campaigns.find(c=>c.id===this.cid)}
  },
  watch:{
    's.video_folder'(value){this.storageInput=value||''},
    autoMetrics(value){localStorage.setItem('autoMetrics', value?'yes':'no')},
    specKey:{immediate:true,handler(){
      const spec=this.spec
      this.logo=null
      this.editor=spec?JSON.parse(JSON.stringify({rules:this.normal(spec.rules),ranges:spec.ranges,offset:spec.offset,checked:spec.checked||[]})):null
      this.briefLine=0
      this.termInput=this.editor?.rules.terms.join(', ')||''
      this.tagInput=spec?.rules.tags.join(' ')||''
      this.renderTags=this.active?.rules.tags.join(' ')||''
      this.timed=!!spec?.ranges.length
      if(spec?.rules.file_only||this.isPodcast(this.campaign))this.online=false
    }},
    's.audience':{deep:true,handler(a){
      this.aud={languages:[...(a?.languages||[])],countries:Object.entries(a?.countries||{}).slice(0,12).map(([c,v])=>c+' '+v).join(', ')}
    }},
    aiKey:{immediate:true,handler(){
      const v=this.s.ai_view
      if(v)this.aiForm={enabled:v.enabled,allow:{...v.allow},tasks:v.tasks.map(t=>({...t,pick:t.provider+'|'+t.model}))}
    }},
    'budget.limit.currency'(v){this.limitCurrency=v||'usd'},
    editKey:{immediate:true,handler(){
      this.caption=null
      this.past=null
      this.picture=''
      this.border={start:this.job?.range?.[0]??0,end:this.job?.range?.[1]??0}
      this.version=''
      this.shots=JSON.parse(JSON.stringify(this.job?.shots||[]))
      this.cutChoice=(this.job?.suggestions||[]).filter(c=>c.applied).map(c=>c.id)
    }},
    'job.variant'(v){this.version=v?'variant':''},
    lastSource:{handler(j){
      // The report of a search is loaded once per state, not with every poll.
      if(!j?.search)return
      if(this.reportKey.split('/')[0]!==j.id)Object.assign(this,{again:{low:j.low,high:j.high,count:j.count},taken:[],sourceAt:null})
      if(this.reportOf(j)!==this.reportKey)this.loadReport(j)
    }},
    profile(value){if(value==='rap')this.fineCut='off'},
    releasable(list){this.picked=this.picked.filter(id=>list.some(j=>j.id===id))},
    hookKey(){this.saved='';this.hook=this.job?.hook||''},
    draftKey(key,previous){
      if(this.selected==='blank')delete this.edits[previous]
      else if(previous?.includes('/preview/'))this.edits[previous]={title:this.draftTitle,description:this.draftDescription}
      this.vis='private'
      this.draftTitle=this.edits[key]?.title??this.job?.title??''
      this.draftDescription=this.edits[key]?.description??this.job?.description??''
    },
    tab(){this.vis='private';this.when='';this.picked=[];this.touch()},
    online(){this.file=''}
  },
  methods:{
    normal(rules){
      if(!rules)return rules
      return {...rules,terms:rules.terms||[],countries:rules.countries||[],share:rules.share||0,likes:!!rules.likes,
        persons:rules.persons||[],aliases:rules.aliases||[],banned:rules.banned||[],reference_url:rules.reference_url||'',source_url:rules.source_url||'',
        cut_notes:rules.cut_notes||'',local_only:!!rules.local_only,ranges_only:!!rules.ranges_only,platforms:rules.platforms||[],external_approval:!!rules.external_approval,deadline:rules.deadline||''}
    },
    openPoints(j){return (j.findings||[]).filter(f=>f.level==='block'||f.level==='check'&&!j.seen?.[f.id])},
    usd(micro){const v=(micro||0)/1e6;return new Intl.NumberFormat('de-DE',{style:'currency',currency:'USD',maximumFractionDigits:v&&v<0.1?4:2}).format(v)},
    num4(n){return (n||0).toLocaleString('de-DE',{maximumFractionDigits:4})},
    size(n){return n>=1073741824?this.num(n/1073741824)+' GB':this.num(n/1048576)+' MB'},
    listOf(event){return event.target.value.split(',').map(t=>t.trim()).filter(Boolean)},
    taskName(id){return this.s.ai_view?.tasks.find(t=>t.id===id)?.label||id},
    estimateOf(id){return this.s.jobs.find(j=>j.id===id)?.ai_estimate},
    batchName(id){const j=this.s.jobs.find(j=>j.id===id);return j?j.campaign.name+' · '+this.stamp(j.created):'Gelöschter Auftrag'},
    storageOf(job){return this.s.storage?.kept.find(k=>k.job===(job.batch||job.id))},
    cancel(id){if(confirm('Auftrag nach dem laufenden Schritt abbrechen? Fertige Clips bleiben erhalten, der Rest lässt sich fortsetzen.'))this.quick('cancel',id)},
    reportOf(j){return [j.id,j.search?.at].join('/')},
    async loadReport(j){
      const key=this.reportOf(j)
      this.reportKey=key
      const r=await fetch('/search/'+j.id).catch(()=>null)
      if(r?.ok&&this.reportKey===key)this.report=await r.json()
    },
    requestsOf(search){return Object.values(search?.requests||{}).reduce((a,t)=>({sent:a.sent+t.requests,hits:a.hits+t.hits}),{sent:0,hits:0})},
    searchAgain(){this.act('search_again',{job:this.lastSource.id,data:{low:this.again.low,high:this.again.high,count:this.again.count}})},
    takePassages(){
      if(confirm(this.taken.length+' Stellen trotz Ablehnung als Entwurf schneiden? Der Einwand bleibt als offener Punkt sichtbar.'))this.act('take_passages',{job:this.lastSource.id,data:{ids:this.taken}})
    },
    showSource(row){
      this.sourceAt=row
      this.$nextTick(()=>{const v=this.$refs.sourcePlayer;if(v){v.currentTime=Math.max(0,row.start);v.play().catch(()=>{})}})
    },
    sourceTime(event){if(this.sourceAt&&event.target.currentTime>this.sourceAt.end)event.target.pause()},
    // One cut before and after it, played from the scene copy without a new render.
    playCut(c,skip){
      this.cutPlay={id:c.id,skip,from:Math.max(0,c.start-1.5),to:Math.min(this.job.scene,c.end+1.5),start:c.start,end:c.end}
      this.$nextTick(()=>{const v=this.$refs.cutPlayer?.[0]||this.$refs.cutPlayer;if(v){v.currentTime=this.cutPlay.from;v.play().catch(()=>{})}})
    },
    cutTime(event){
      const v=event.target,p=this.cutPlay
      if(!p)return
      if(p.skip&&v.currentTime>=p.start&&v.currentTime<p.end)v.currentTime=p.end
      if(v.currentTime>=p.to)v.pause()
    },
    sizeWith(c){return this.job.duration+(c.applied?1:-1)*(c.end-c.start)},
    cutState(c){return c.stale?'veraltet, bitte prüfen':c.applied?'übernommen':c.declined?'abgelehnt':'Vorschlag'},
    decideCut(c,state){this.edit('cut_state',{cut:c.id,state})},
    async loadHistory(){
      const id=this.job.id,r=await fetch('/history/'+id)
      if(r.ok&&this.job?.id===id)this.past=await r.json()
    },
    confirmFinding(f){
      const undo=!!this.job.seen?.[f.id],data={finding:f.id,undo}
      if(f.needs_reason&&!undo){
        data.reason=prompt('Warum ist das hier in Ordnung? Die Begründung steht im Verlauf.')
        if(!data.reason?.trim())return
      }
      this.quick('seen',this.job.id,data)
    },
    async takeHeard(){
      const words=this.job.heard_again.words
      await this.loadCaptions()
      if(!this.caption)return
      this.caption=[...this.caption,...words.map(w=>({w:w.w,s:w.s,e:w.e}))].sort((a,b)=>a.s-b.s)
    },
    sendSource(event){
      const file=event.target.files[0]
      if(!file)return
      const data=new FormData()
      data.set('job',this.job.id)
      data.set('source',file)
      this.send('source',data)
      event.target.value=''
    },
    async addCampaign(event){
      const f=new FormData(event.target),data={name:f.get('name'),url:f.get('url'),brief:f.get('brief'),membership:f.get('membership'),currency:f.get('currency').toLowerCase()}
      if(f.get('rate'))data.rate=Math.round(Number(f.get('rate'))*100)
      if(await this.quick('campaign','',data))event.target.reset()
    },
    async secret(provider,action,key=''){
      this.error=''
      try{
        const r=await fetch('/secret',{method:'POST',headers:{'X-Studio':this.s.token,'Content-Type':'application/json'},body:JSON.stringify({provider,action,key})})
        if(!r.ok){this.error=(await r.json()).detail;return false}
        await this.poll()
        return true
      }catch{this.error='Studio nicht erreichbar.';return false}
    },
    async saveKey(provider,event){
      const field=event.target.elements.key,value=field.value
      // The field is emptied before anything else can read it.
      field.value=''
      await this.secret(provider,'set',value)
    },
    removeKey(p){if(confirm('Schlüssel für '+p.label+' löschen? YouTube und Content Rewards bleiben verbunden.'))this.secret(p.id,'delete')},
    saveLimit(event){
      const f=new FormData(event.target),data={amount:Number(f.get('amount')),currency:this.limitCurrency,period:f.get('period'),confirmed:f.has('confirmed')}
      if(data.currency==='eur')Object.assign(data,{rate:Number(f.get('rate')),rate_source:f.get('rate_source'),rate_date:f.get('rate_date')})
      this.quick('limit','',data)
    },
    saveAI(){
      const tasks=Object.fromEntries(this.aiForm.tasks.map(t=>{const [provider,model]=t.pick.split('|');return [t.id,{provider,model}]}))
      const cloud=this.aiForm.tasks.filter(t=>!/^(local|none)\|/.test(t.pick))
      const whole=cloud.some(t=>t.id==='topics')?'\n\nNeu: Die Themensuche sendet das Transkript der GANZEN Aufnahme, nicht nur einzelne Ausschnitte.':''
      if(this.aiForm.enabled&&cloud.length&&!confirm('An OpenAI werden gesendet:\n\n'+cloud.map(t=>'• '+t.label+': '+t.sends).join('\n')+whole+'\n\nEinschalten?'))return
      this.quick('ai','',{enabled:this.aiForm.enabled,allow:this.aiForm.allow,tasks})
    },
    clarifyCost(id,event){const f=new FormData(event.target);this.quick('clarify_cost',id,{amount:Number(f.get('amount')),note:f.get('note')})},
    privateBlockers(j){return [...(this.s.checks?.[j.id]||[]),...this.openPoints(j).map(f=>f.title)]},
    reviewOf(j){const r=j.copy_review;return !!r?.text&&r.title===j.title&&r.description===j.description&&r.hook===(j.hook||'')},
    campaignOf(id){return this.s.campaigns.find(c=>c.id===id)||{name:id}},
    policyOf(id){return this.s.policies?.[id]||{mode:'guided'}},
    outdatedClips(id){const p=this.s.profiles?.[id];return p?this.jobs.filter(j=>j.campaign.id===id&&j.phase==='preview'&&j.rules&&j.brief_id!==p.version).length:0},
    num(n){return (n||0).toLocaleString('de-DE',{maximumFractionDigits:1})},
    round(n){return Math.round(n*10)/10},
    sums(o){return Object.entries(o||{}).map(([c,v])=>this.amount(v,c)).join(' + ')||'–'},
    stampOf(t){return this.clock(Math.floor(t))+','+Math.floor(t*10%10)},
    touch(){this.lastTouch=Date.now()},
    // Scene and clip differ by removed passages and the optional still opening.
    gone(){return (this.job?.suggestions||[]).filter(c=>c.applied).sort((a,b)=>a.start-b.start)},
    // The rendered cut list in whole frames, as the renderer used it. Clips from before
    // it was stored fall back to the confirmed passages.
    cutList(){
      const p=this.job?.plan
      if(p?.frames?.length)return {lead:p.lead/p.fps,parts:p.frames.map(([a,b])=>[a/p.fps,b/p.fps])}
      const parts=[];let at=0
      for(const c of this.gone()){if(c.start>at)parts.push([at,c.start]);at=Math.max(at,c.end)}
      parts.push([at,Infinity])
      return {lead:this.job?.lead||0,parts}
    },
    clipTime(t){const {lead,parts}=this.cutList();return parts.reduce((x,[a,b])=>x+Math.min(Math.max(t-a,0),b-a),0)+lead},
    // The picture at a joint is the first of the part behind it, an end there closes the part before.
    sceneTime(t,end=false){
      const {lead,parts}=this.cutList()
      let x=Math.max(0,t-lead)
      for(const [a,b] of parts){
        if(x<b-a-1e-9||(end&&x<=b-a+1e-9))return a+x
        x-=b-a
      }
      return parts[parts.length-1][1]
    },
    seek(t,play=false){
      this.touch()
      const video=this.$refs.player
      if(!video)return
      video.currentTime=Math.max(0,t)
      if(play)video.play()
    },
    async quick(action,id='',data={}){
      this.error=''
      try{
        const r=await fetch('/quick',{method:'POST',headers:{'X-Studio':this.s.token,'Content-Type':'application/json'},body:JSON.stringify({action,id,data})})
        if(!r.ok){const d=(await r.json()).detail;this.error=typeof d==='string'?d:'Bitte alle Eingaben prüfen.';return false}
        await this.poll()
        return true
      }catch{this.error='Studio nicht erreichbar.';return false}
    },
    edit(action,data){this.releaseVideo();return this.act(action,{fingerprint:this.job.fingerprint,data})},
    async loadCaptions(){
      const id=this.job.id
      const r=await fetch('/edit/'+id)
      if(!r.ok){this.error=(await r.json()).detail;return}
      const data=await r.json()
      if(this.job?.id!==id)return
      this.caption=data.words.map(w=>({w:w.w,s:w.s,e:w.e}))
      this.wordAt=-1
      this.captionSaved=JSON.stringify(this.caption)
    },
    async addWord(from,to){
      if(!this.caption)await this.loadCaptions()
      if(!this.caption)return
      let s=this.sceneTime(from),e=this.sceneTime(to)
      const next=this.caption.find(w=>w.s>=s-0.001),hit=this.caption.find(w=>w.s<s&&w.e>s)
      if(hit)s=hit.e
      const limit=next?next.s:this.job.scene
      e=Math.min(e,limit)
      if(e-s<0.1)e=Math.min(s+0.3,limit)
      if(e-s<0.05){this.error='An dieser Stelle steht bereits ein Untertitel. Das vorhandene Wort ergänzen.';return}
      const word={w:'',s:Math.round(s*1000)/1000,e:Math.round(e*1000)/1000}
      this.caption.push(word)
      this.caption.sort((a,b)=>a.s-b.s)
      this.wordAt=this.caption.indexOf(word)
      this.$nextTick(()=>document.querySelectorAll('.word input')[this.caption.findIndex(w=>w.s===word.s&&!w.w)]?.focus())
    },
    // Start and end of one caption word, typed as clip time and kept between its neighbours.
    setTime(key,value){
      const w=this.caption[this.wordAt],clip=Number(value)
      if(!w||!Number.isFinite(clip))return
      const before=this.caption[this.wordAt-1],after=this.caption[this.wordAt+1]
      // An end at a removed passage belongs to the part before it. The shortest length
      // never pushes a border past the neighbouring word.
      let t=this.sceneTime(clip,key==='e')
      if(key==='s'){const low=before?before.e:0;t=Math.min(Math.max(t,low),Math.max(low,w.e-0.05))}
      else{const high=after?after.s:this.job.scene;t=Math.max(Math.min(t,high),Math.min(high,w.s+0.05))}
      w[key]=Math.round(t*1000)/1000
    },
    async showWord(at){
      if(!this.caption)await this.loadCaptions()
      if(!this.caption)return
      const t=this.sceneTime(at)
      // The word that holds this moment. Only between two words the next one counts.
      const inside=this.caption.findIndex(w=>w.s<=t+0.001&&t<w.e)
      this.wordAt=inside<0?this.caption.findIndex(w=>w.e>t-0.05):inside
      this.$nextTick(()=>document.querySelectorAll('.word input')[this.wordAt]?.focus())
    },
    compare(ids){
      const applied=this.job.suggestions.filter(c=>c.applied).map(c=>c.id)
      this.cutChoice=[...new Set([...applied,...ids])]
      this.edit('variant',{cuts:this.cutChoice})
    },
    open(id){this.selected=id;this.tab='Prüfbereich'},
    openTask(t){if(t.campaign)this.cid=t.campaign;if(t.job&&t.tab==='Prüfbereich')this.selected=t.job;this.tab=t.tab},
    doTask(t){
      if(t.action==='unpause')return this.quick('pause','',{on:false})
      if(t.action==='unhalt')return this.quick('halt','',{on:false})
      if(t.action==='submit')return this.submit(t.job)
      this.act(t.action,{job:t.job})
    },
    clarify(text){const note=prompt('Was wurde geklärt, mit wem und wann?');if(note?.trim())this.quick('clarify',this.cid,{text,note})},
    saveAudience(){
      const countries={}
      for(const part of this.aud.countries.split(/[,;\n]+/).map(p=>p.trim()).filter(Boolean)){
        const m=part.match(/^([a-z]{2})\s*:?\s*([\d.]+)\s*%?$/i)
        if(!m){this.error='Länder wie „DE 62, US 4.5“ eintragen.';return}
        countries[m[1].toUpperCase()]=Number(m[2])
      }
      this.quick('audience','',{languages:this.aud.languages,countries})
    },
    savePolicy(id,event){
      const f=new FormData(event.target),data={mode:f.get('mode'),channel:this.s.channel?.id||''}
      if(data.mode==='rule'){
        for(const k of ['daily','gap','start_hour','end_hour','count'])data[k]=Number(f.get(k))
        Object.assign(data,{folder:f.get('folder'),exceptions:f.get('exceptions'),visibility:f.get('visibility'),submit:f.has('submit'),confirmed:f.has('confirmed')})
      }
      this.quick('policy',id,data)
    },
    proof(id,key,event){
      const f=new FormData(event.target)
      this.quick('proof',id,{key,note:f.get('note'),...(f.get('value')?{value:Number(f.get('value'))}:{})})
    },
    decide(id,event){const f=new FormData(event.target);this.quick('decision',id,{state:f.get('state'),reason:f.get('reason')})},
    pay(id,event){
      const f=new FormData(event.target)
      this.quick('payment',id,{state:f.get('state'),amount:Math.round(Number(f.get('amount'))*100),currency:f.get('currency').toLowerCase(),note:f.get('note')})
    },
    async addCost(event){
      const f=new FormData(event.target)
      if(await this.quick('cost','',{amount:Math.round(Number(f.get('amount'))*100),campaign:f.get('campaign'),note:f.get('note')}))event.target.reset()
    },
    incident(id){if(confirm('Diesen Vorfall im Verlauf und in der Auswertung festhalten?'))this.quick('incident',id,{text:'Unbeabsichtigte oder doppelte Veröffentlichung'})},
    unlock(id){if(confirm('Hast du in YouTube Studio geprüft, dass dieses Video nicht vorhanden ist? Danach ist ein neuer Upload möglich.'))this.act('confirm_absent',{job:id,approved:true})},
    saveText(){return this.quick('text',this.job.id,{title:this.draftTitle,description:this.draftDescription})},
    startTime(){return this.when?new Date(this.when).getTime()/1000:null},
    approveBatch(event){
      const f=new FormData(event.target),names=this.releasable.filter(j=>this.picked.includes(j.id)).map(j=>'• '+j.title).join('\n')
      if(!confirm((this.vis==='public'?'Öffentlich':'Privat')+' auf '+this.s.channel.name+' freigeben:\n\n'+names))return
      this.act('approve',{approved:true,data:{ids:this.releasable.filter(j=>this.picked.includes(j.id)).map(j=>j.id),channel:this.s.channel.id,visibility:this.vis,
        submit:f.has('submit'),verified:f.has('verified'),spoken:f.has('verified'),start:this.startTime(),gap:this.gap}})
    },
    workTime(){
      // Count only visible, recently used review time as manual work.
      const playing=this.$refs.player&&!this.$refs.player.paused
      if(this.tab==='Prüfbereich'&&this.job&&!this.job.demo&&document.visibilityState==='visible'&&(playing||Date.now()-this.lastTouch<60000))this.quick('effort',this.job.id,{seconds:15})
    },    requiresManual(job){
      const c=job?.campaign
      return !!job?.rules?.manual||!!this.s.profiles?.[c?.id]?.rules.manual||this.isPodcast(c)
    },
    isPodcast(c){
      const text=[c?.name,c?.brief].join(' ').toLowerCase()
      return text.includes('higgsfield')&&text.includes('20vc')
    },
    seconds(value){
      if(!/^(?:\d{1,2}:)?\d{1,3}:[0-5]\d$/.test(value))return NaN
      const parts=value.split(':').map(Number)
      if(parts.length===3&&parts[1]>59)return NaN
      return parts.reduce((s,n)=>60*s+n,0)
    },
    lengthOf(row){return this.seconds(row.end)-this.seconds(row.start)},
    validCut(row){
      const {rules,offset}=this.editor
      const seconds=this.lengthOf(row)
      return Number.isFinite(offset)&&this.seconds(row.start)+offset>=0&&this.seconds(row.end)+offset<=14400&&seconds>=rules.low&&seconds<=rules.high
    },
    overlap(row){return this.chosen.some(r=>r!==row&&this.seconds(row.start)<this.seconds(r.end)&&this.seconds(r.start)<this.seconds(row.end))},
    chooseCuts(){
      this.editor.ranges.forEach(r=>{r.selected=false})
      for(const row of this.editor.ranges){
        if(this.chosen.length>=10)break
        row.selected=this.validCut(row)&&!this.overlap(row)
      }
    },
    clock(value){
      const seconds=Math.max(0,Math.round(value))
      const pad=n=>String(n).padStart(2,'0')
      return (seconds>=3600?Math.floor(seconds/3600)+':':'')+pad(Math.floor(seconds/60)%60)+':'+pad(seconds%60)
    },
    clearCache(){
      if(confirm('Gespeicherte Whisper-Transkripte im aktuellen Videoordner löschen? Clips, Profile und Quelldateien bleiben erhalten.'))this.act('clear_cache',{approved:true})
    },
    elapsed(seconds){return Math.floor(seconds/60)+':'+String(seconds%60).padStart(2,'0')+' min'},
    importBrief(useAI){
      const file=this.$refs.brief.files[0]
      if(!file){this.error='Briefing als Markdown oder TXT auswählen.';return}
      if((this.dirty||this.s.proposal)&&!confirm('Offenen Entwurf einschließlich ungespeicherter Änderungen und Logo-Auswahl durch einen neuen Import ersetzen?'))return
      const data=new FormData()
      data.set('campaign',this.cid)
      data.set('brief',file)
      data.set('use_ai',String(useAI))
      this.send('briefing',data)
    },
    saveProfile(discard=false){
      const data=new FormData()
      data.set('campaign',this.cid)
      data.set('revision',this.spec.id)
      if(discard)data.set('discard','true')
      else{
        if(!confirm('Geprüftes Profil für '+this.campaign.name+' speichern?'+(this.active&&this.dirty?' Alte Vorschauen danach gegen das neue Profil prüfen. Neu gerendert wird nur, wenn sich Bild oder Untertitel ändern.':'')))return
        data.set('confirmed','true')
        data.set('data',JSON.stringify(this.editor))
        if(this.logo)data.set('logo',this.logo)
      }
      this.send('profile',data)
    },
    fmt(n){return n.toLocaleString('de-DE')},
    stamp(t){return new Date(t*1000).toLocaleString('de-DE',{day:'2-digit',month:'2-digit',year:'2-digit',hour:'2-digit',minute:'2-digit',timeZoneName:'short'})},
    left(j){return Math.max(0,Math.ceil((j.sent+1800-this.s.now)/60))},
    amount(v,c){return c==='usd'?new Intl.NumberFormat('de-DE',{style:'currency',currency:'USD'}).format(v/100):v+' '+c+' (kleinste Einheit)'},
    rate(c){return c.country_rates?'Vergütung nach Land':c.rate?this.amount(c.rate.value,c.rate.currency)+(c.kind==='cpm'?' / 1.000':' / Post'):(c.kind||'')},
    totals(k){return this.s.totals?(Object.entries(this.s.totals).map(([c,v])=>this.amount(v[k],c)).join(' + ')||'0'):'–'},
    measure(){
      if(this.busy||!this.autoMetrics||this.error||this.s.error||!this.s.channel)return
      const now=this.s.now
      const due=this.publicJobs.some(j=>!j.sample&&now-j.sent>=86400&&now-j.sent<172800&&now-(j.checked||0)>=1800)
      if(due)this.act('metrics')
    },
    async poll(){
      if(this.fetching)return
      this.fetching=true
      try{
        const res=await fetch('/state')
        if(!res.ok)throw Error()
        const data=await res.json()
        const first=data.jobs.find(j=>!j.removed)
        if(first?.id!==this.jobs[0]?.id||data.jobs.some(j=>j.id===this.selected&&j.removed))this.selected=first?.id||''
        if(this.cid!=='local'&&!data.campaigns.some(c=>c.id===this.cid))this.cid='local'
        this.s=data
        if(this.error==='Studio nicht erreichbar.')this.error=''
      }catch{this.error='Studio nicht erreichbar.'}
      finally{this.fetching=false}
    },
    async send(route,body,queue=false){
      // A new cut may join the work list while another order is running.
      if(queue?this.pending||!this.s.token:this.busy)return
      this.pending=true
      this.error=''
      try{
        const headers={'X-Studio':this.s.token}
        if(route==='action')headers['Content-Type']='application/json'
        const r=await fetch('/'+route,{method:'POST',headers,body})
        if(!r.ok){
          const msg=(await r.json()).detail
          this.error=typeof msg==='string'?msg:'Bitte alle Eingaben prüfen.'
        }
        await this.poll()
      }catch{this.error='Studio nicht erreichbar.'}
      finally{this.pending=false}
    },
    act(action,extra={}){return this.send('action',JSON.stringify({action,job:this.job?.id||'',...extra}))},
    reconnect(){if(confirm('Lokale Creator-Anmeldung entfernen und das Konto neu verbinden?'))this.act('reconnect')},
    sync(){this.act('sync')},
    exportBatch(){
      const count=this.batch.filter(j=>j.fingerprint).length
      if(confirm(count+' fertige Clips als zusätzliche MP4-Kopien in einem neuen Unterordner speichern? '+(this.s.video_folder||this.s.default_folder)))this.act('export_batch')
    },
    async saveVideo(){
      if(this.busy||!this.job?.fingerprint)return
      const j=this.job
      const url='/video/'+j.id+'?v='+j.fingerprint
      const name='ClipSmelt-'+j.id.slice(0,8)+'.mp4'
      this.saved=''
      this.error=''
      this.exporting=true
      try{
        if(!window.showSaveFilePicker){
          const a=document.createElement('a')
          a.href=url
          a.download=name
          a.click()
          return
        }
        const file=await window.showSaveFilePicker({suggestedName:name,types:[{description:'MP4-Video',accept:{'video/mp4':['.mp4']}}]})
        const r=await fetch(url)
        if(!r.ok||!r.body)throw Error()
        await r.body.pipeTo(await file.createWritable())
        if(this.job?.fingerprint===j.fingerprint)this.saved=file.name+' gespeichert.'
      }catch(e){if(e.name!=='AbortError')this.error='Speichern fehlgeschlagen. Laufwerk und Speicherplatz prüfen.'}
      finally{this.exporting=false}
    },
    resetEditor(){
      if(this.busy)return
      const edited=this.job?.phase==='preview'&&(this.draftTitle!==(this.job.title||'')||this.draftDescription!==(this.job.description||'')||this.changedHook)
      if(!confirm((edited?'Ungespeicherte Änderungen gehen verloren. ':'')+'Schnittplatz leeren und Eingaben zurücksetzen? Gespeicherte Clips und Verbindungen bleiben erhalten.'))return
      Object.assign(this,{cid:'local',selected:'blank',file:'',online:false,profile:'speech',whisper:'auto',
        count:1,keepDays:0,fineCut:'auto',autoFix:true,aiCap:'',sourceSize:0,autoVoice:true,speakerZoom:true,useAI:true,vis:'private',draftTitle:'',draftDescription:'',hook:'',error:'',resetKey:this.resetKey+1})
    },
    render(event){
      if(this.dirty||this.cutError)return
      const form=new FormData(event.target)
      form.set('cache',String(this.cache))
      form.set('fine_cut',this.profile==='rap'?'off':this.fineCut)
      form.set('auto_fix',String(this.autoFix))
      form.set('keep_days',String(this.keepDays))
      if(this.aiCap!==''&&this.aiCap!=null)form.set('ai_cap',String(this.aiCap))
      form.set('auto_voice',String(this.cid!=='local'&&this.autoVoice))
      form.set('speaker_zoom',String(this.profile==='speech'&&this.speakerZoom))
      if(this.active){
        form.set('brief_id',this.active.id)
        if(this.useCuts)form.set('selection',JSON.stringify(this.chosen))
      }
      for(const field of ['source','voice','sub','vocals'])if(!form.get(field)?.size)form.delete(field)
      this.send('render',form,true)
    },
    generate(){
      if((this.job.draft||this.draftTitle!==this.job.title||this.draftDescription!==this.job.description||this.changedHook||this.job.hook)&&!confirm('Titel, Beschreibung und Einstieg durch neue Vorschläge ersetzen?'))return
      this.act('draft',{fingerprint:this.job.fingerprint})
    },
    updateHook(){this.act('hook',{fingerprint:this.job.fingerprint,hook:this.hook.trim()})},
    review(){this.act('check',{fingerprint:this.job.fingerprint,title:this.draftTitle,description:this.draftDescription})},
    releaseVideo(){
      const video=this.$refs.player
      if(video){video.pause();video.removeAttribute('src');video.load()}
    },
    discard(all=false){
      const what=all?'Alle '+this.batch.length+' lokalen Clips dieses Stapels':'Diesen lokalen Clip'
      if(!confirm(what+' samt Arbeitsdateien löschen? Fehlt der Ordner, wird nur der Listeneintrag entfernt. YouTube, Einreichungen und separate Exporte bleiben erhalten.'))return
      this.releaseVideo()
      this.act(all?'discard_batch':'discard',{approved:true})
    },
    cleanup(){
      const ids=this.s.scan?.ids||[]
      if(ids.length&&confirm(ids.length+' Einträge ohne Clipordner aus dem Schnittplatz entfernen? Es werden keine Dateien oder YouTube-Videos gelöscht.')){
        this.act('cleanup',{ids,approved:true})
      }
    },
    submit(id){if(confirm('Diesen Short jetzt bei Content Rewards einreichen?'))this.act('submit',{approved:true,job:id})},
    async upload(event){
      if(this.changedHook||this.missingPrefix||this.legacy||!this.s.channel||!this.draftTitle.trim())return
      const data=new FormData(event.target)
      const submit=data.has('submit')
      const planned=this.startTime()
      if(!confirm((this.vis==='public'?'Öffentlich':'Privat')+' auf '+this.s.channel.name+(planned?' am '+this.stamp(planned):'')+' hochladen'+(submit?' und bei Content Rewards einreichen':'')+'?'))return
      if(planned){
        const id=this.job.id
        if(this.textChanged&&!await this.saveText())return
        return this.act('approve',{job:id,approved:true,data:{ids:[id],channel:this.s.channel.id,visibility:this.vis,submit,synthetic:data.has('synthetic'),
          verified:data.has('verified'),spoken:data.has('spoken'),start:planned}})
      }
      this.act('upload',{approved:true,verified:data.has('verified'),spoken:data.has('spoken'),title:data.get('title'),description:data.get('description'),submit,
        channel:this.s.channel.id,visibility:this.vis,synthetic:data.has('synthetic'),fingerprint:this.job.fingerprint})
    }
  },
  mounted(){this.poll();setInterval(()=>this.poll(),1800);setInterval(()=>this.measure(),60000);setInterval(()=>this.workTime(),15000)}
}).mount('#app')
