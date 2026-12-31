const { createApp } = Vue
createApp({
  data: () => ({
    tabs:['Schnittplatz','Kampagnen','Verbindungen'],tab:'Schnittplatz',
    profile:'speech',whisper:'auto',
    s:{jobs:[],campaigns:[],local:{id:'local',name:'Lokaler Schnitt'}},
    cid:'local', online:false, selected:'', file:'', vis:'private', pending:false, draftTitle:'', draftDescription:'',
    error:'', phases:{preview:'Vorschau',failed:'Fehler',rendering:'In Arbeit',uploading:'Upload',
    uploaded:'Hochgeladen',submitted:'Eingereicht',uncertain:'Status unklar'}
  }),
  computed:{
    top(){return this.s.campaigns.find(c=>c.kind==='cpm'&&c.rate?.currency==='usd')},
    jobs(){return this.s.jobs},
    draftKey(){return [this.job?.id,this.job?.phase,this.s.channel?.id].join('/')},
    job(){return this.jobs.find(j=>j.id===this.selected)||this.jobs[0]},
    busy(){return !this.s.token||this.pending||!!this.s.busy},
    campaign(){return this.s.campaigns.find(c=>c.id===this.cid)}
  },
  watch:{
    draftKey(){
      this.vis='private'
      this.draftTitle=this.job?.title||''
      this.draftDescription=this.job?.description||''
    },
    tab(){this.file='';this.vis='private'},
    online(){this.file=''}
  },
  methods:{
    fmt(n){return n.toLocaleString('de-DE')},
    stamp(t){return new Date(t*1000).toLocaleString('de-DE',{dateStyle:'short',timeStyle:'short'})},
    left(j){return Math.max(0,Math.ceil((j.sent+1800-this.s.now)/60))},
    amount(v,c){return c==='usd'?new Intl.NumberFormat('de-DE',{style:'currency',currency:'USD'}).format(v/100):v+' '+c+' (kleinste Einheit)'},
    rate(c){return c.rate?this.amount(c.rate.value,c.rate.currency)+(c.kind==='cpm'?' / 1.000':' / Post'):(c.kind||'')},
    totals(k){return this.s.totals?(Object.entries(this.s.totals).map(([c,v])=>this.amount(v[k],c)).join(' + ')||'0'):'–'},
    async poll(){
      if(this.fetching)return
      this.fetching=true
      try{
        const res=await fetch('/state')
        if(!res.ok)throw Error()
        const data=await res.json()
        if(data.jobs[0]?.id!==this.jobs[0]?.id)this.selected=data.jobs[0]?.id||''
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
    render(event){
      const form=new FormData(event.target)
      for(const field of ['source','voice','sub','vocals'])if(!form.get(field)?.size)form.delete(field)
      this.send('render',form)
    },
    discard(){if(confirm('Diese lokale Vorschau und ihre Arbeitsdateien löschen?'))this.act('discard')},
    submit(){if(confirm('Diesen Short jetzt bei Content Rewards einreichen?'))this.act('submit',{approved:true})},
    upload(event){
      const data=new FormData(event.target)
      const submit=data.has('submit')
      if(!confirm((this.vis==='public'?'Öffentlich':'Privat')+' auf '+this.s.channel.name+' hochladen'+(submit?' und bei Content Rewards einreichen':'')+'?'))return
      this.act('upload',{approved:true,title:data.get('title'),description:data.get('description'),submit,
        channel:this.s.channel.id,visibility:this.vis,synthetic:data.has('synthetic'),fingerprint:this.job.fingerprint})
    }
  },
  mounted(){this.poll();setInterval(()=>this.poll(),1800)}
}).mount('#app')
