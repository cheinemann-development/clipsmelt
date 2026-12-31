const { createApp } = Vue
createApp({
  data: () => ({
    tabs:['Schnittplatz','Kampagnen','Titelanalyse','Verbindungen'],tab:'Schnittplatz',
    autoVoice:true,speakerZoom:true,cache:true, editor:null, timed:false, logo:null, tagInput:'', renderTags:'',
    edits:{}, storageInput:'', exporting:false, saved:'', autoMetrics:localStorage.getItem('autoMetrics')==='yes', count:1, resetKey:0, useAI:true, hook:'', profile:'speech',whisper:'auto',
    s:{jobs:[],campaigns:[],local:{id:'local',name:'Lokaler Schnitt'}},
    cid:'local', online:false, selected:'', file:'', vis:'private', pending:false, draftTitle:'', draftDescription:'',
    error:'', phases:{preview:'Vorschau',failed:'Fehler',rendering:'In Arbeit',uploading:'Upload',
    uploaded:'Hochgeladen',submitted:'Eingereicht',uncertain:'Status unklar'}
  }),
  computed:{
    active(){return this.s.profiles?.[this.cid]},
    proposal(){return this.s.proposal?.campaign===this.cid?this.s.proposal:null},
    spec(){return this.proposal||this.active},
    specKey(){return this.cid+'/'+(this.spec?.id||'')},
    dirty(){return !!this.editor&&(!!this.proposal||!!this.logo||JSON.stringify(this.editor.rules)!==JSON.stringify(this.active?.rules)||this.editor.offset!==this.active?.offset)},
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
      this.editor=spec?JSON.parse(JSON.stringify({rules:spec.rules,ranges:spec.ranges,offset:spec.offset})):null
      this.tagInput=spec?.rules.tags.join(' ')||''
      this.renderTags=this.active?.rules.tags.join(' ')||''
      this.timed=!!spec?.ranges.length
      if(spec?.rules.file_only||this.isPodcast(this.campaign))this.online=false
    }},
    hookKey(){this.saved='';this.hook=this.job?.hook||''},
    draftKey(key,previous){
      if(this.selected==='blank')delete this.edits[previous]
      else if(previous?.includes('/preview/'))this.edits[previous]={title:this.draftTitle,description:this.draftDescription}
      this.vis='private'
      this.draftTitle=this.edits[key]?.title??this.job?.title??''
      this.draftDescription=this.edits[key]?.description??this.job?.description??''
    },
    tab(){this.vis='private'},
    online(){this.file=''}
  },
  methods:{
    requiresManual(job){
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
      this.editor.ranges.forEach(r=>r.selected=false)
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
        if(!confirm('Geprüftes Profil für '+this.campaign.name+' speichern?'+(this.active&&this.dirty?' Bei neuen Regeln oder neuem Logo müssen alte Vorschauen neu geschnitten werden.':'')))return
        data.set('confirmed','true')
        data.set('data',JSON.stringify(this.editor))
        if(this.logo)data.set('logo',this.logo)
      }
      this.send('profile',data)
    },
    fmt(n){return n.toLocaleString('de-DE')},
    stamp(t){return new Date(t*1000).toLocaleString('de-DE',{dateStyle:'short',timeStyle:'short'})},
    left(j){return Math.max(0,Math.ceil((j.sent+1800-this.s.now)/60))},
    amount(v,c){return c==='usd'?new Intl.NumberFormat('de-DE',{style:'currency',currency:'USD'}).format(v/100):v+' '+c+' (kleinste Einheit)'},
    rate(c){return c.rate?this.amount(c.rate.value,c.rate.currency)+(c.kind==='cpm'?' / 1.000':' / Post'):(c.kind||'')},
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
    async send(route,body){
      if(this.busy)return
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
        count:1,autoVoice:true,speakerZoom:true,useAI:true,vis:'private',draftTitle:'',draftDescription:'',hook:'',error:'',resetKey:this.resetKey+1})
    },
    render(event){
      if(this.dirty||this.cutError)return
      const form=new FormData(event.target)
      form.set('cache',String(this.cache))
      form.set('auto_voice',String(this.cid!=='local'&&this.autoVoice))
      form.set('speaker_zoom',String(this.profile==='speech'&&this.speakerZoom))
      if(this.active){
        form.set('brief_id',this.active.id)
        if(this.useCuts)form.set('selection',JSON.stringify(this.chosen))
      }
      for(const field of ['source','voice','sub','vocals'])if(!form.get(field)?.size)form.delete(field)
      this.send('render',form)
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
    upload(event){
      if(this.changedHook||this.missingPrefix||this.legacy||!this.s.channel||!this.draftTitle.trim())return
      const data=new FormData(event.target)
      const submit=data.has('submit')
      if(!confirm((this.vis==='public'?'Öffentlich':'Privat')+' auf '+this.s.channel.name+' hochladen'+(submit?' und bei Content Rewards einreichen':'')+'?'))return
      this.act('upload',{approved:true,verified:data.has('verified'),spoken:data.has('spoken'),title:data.get('title'),description:data.get('description'),submit,
        channel:this.s.channel.id,visibility:this.vis,synthetic:data.has('synthetic'),fingerprint:this.job.fingerprint})
    }
  },
  mounted(){this.poll();setInterval(()=>this.poll(),1800);setInterval(()=>this.measure(),60000)}
}).mount('#app')
