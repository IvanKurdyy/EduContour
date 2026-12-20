const {createApp} = Vue
async function api(url, data, method = data === undefined ? 'GET' : 'POST') {
  const options = {method}
  if (data !== undefined) {
    if (data instanceof FormData) options.body = data
    else {
      options.headers = {'Content-Type':'application/json'}
      options.body = JSON.stringify(data)
    }
  }
  const res = await fetch('/api/' + url, options)
  const value = await res.json()
  if (!res.ok) throw Error(typeof value.detail === 'string' ? value.detail : 'Проверь поля формы')
  return value
}
const labels = {
  login:['Вход в кабинет','Войти'], register:['Создать аккаунт','Зарегистрироваться'],
  course:['Новый курс','Опубликовать курс'], submit:['Сдать работу','Отправить репетитору'],
  review:['Проверка работы','Сохранить результат']
}
createApp({
  data:()=>({user:null,courses:[],course:null,page:'catalog',query:'',tab:'Материалы',tabs:['Материалы','Задания','Прогресс'],modal:'',target:null,error:'',busy:false,loading:true,pending:null,
    removalId:null, removalError:'', deleting:false
  }),
  watch:{
    tab(){this.cancelRemoval()},
    course(){this.cancelRemoval()}
  },
  computed:{
    isTeacher(){return this.user?.role==='teacher'},
    filtered(){const q=this.query.trim().toLocaleLowerCase();return this.courses.filter(c=>(this.page!=='mine'||c.mine)&&(c.title+' '+c.teacher).toLocaleLowerCase().includes(q))},
    units(){return this.course.units.filter(x=>x.kind===(this.tab==='Материалы'?'material':'task'))},
    topics(){return [...new Set(this.units.map(x=>x.topic))]},
    allTopics(){return [...new Set(this.course.units.map(x=>x.topic))]},
    heading(){return this.modal==='unit'?(this.tab==='Материалы'?'Новый материал':'Новое задание'):labels[this.modal]?.[0]},
    actionLabel(){return this.modal==='unit'?'Опубликовать':labels[this.modal]?.[1]},
    progress(){return this.course.students.map(s=>{
      const work=this.course.submissions.filter(r=>r.student===s.id)
      const graded=work.filter(r=>r.score!==null)
      const tasks=this.course.units.filter(u=>u.kind==='task').map(u=>{
        const r=work.find(r=>r.unit===u.id)
        return {title:u.title,status:r?(r.score===null?'На проверке':r.score+' / 100'):(this.overdue(u)?'Просрочено':'Ожидает сдачи')}
      })
      return {...s,sent:work.length,total:tasks.length,checked:graded.length,average:graded.length?Math.round(graded.reduce((n,r)=>n+r.score,0)/graded.length):null,tasks}
    })}
  },
  async mounted(){
    try {await this.refresh();await this.route();window.addEventListener('hashchange',()=>this.route())}
    catch(e){this.error=e.message}finally{this.loading=false}
  },
  methods:{
    async refresh(){this.user=await api('me');this.courses=await api('courses')},
    async route(){
      const key=location.hash.slice(1)
      this.error='';this.course=null;this.query=''
      if(/^course\/\d+$/.test(key)&&this.user){
        try{this.course=await api('courses/'+key.split('/')[1]);this.tab='Материалы'}catch(e){this.error=e.message}
      } else this.page=key==='catalog'||!this.user?'catalog':'mine'
    },
    go(page){this.query='';location.hash=page},
    home(){this.go(this.user?'mine':'catalog')},
    heroAction(){if(!this.user)this.open('register');else if(this.isTeacher)this.open('course');else {this.go('catalog');this.$nextTick(()=>document.querySelector('.catalog')?.scrollIntoView())}},
    open(name,target=null){this.error='';this.modal=name;this.target=target;this.$nextTick(()=>{this.$refs.dialog.querySelector('form')?.reset();if(!this.$refs.dialog.open)this.$refs.dialog.showModal()})},
    close(){if(this.busy)return;this.$refs.dialog.close();this.modal='';this.pending=null;this.error=''},
    async enter(c){
      if(!this.user){this.pending=c.id;this.open('login');return}
      try{if(!c.mine)await api('courses/'+c.id+'/join',{});this.courses=await api('courses');this.go('course/'+c.id)}catch(e){this.error=e.message}
    },
    async logout(){try{await api('logout',{});await this.refresh();this.course=null;this.page='catalog';this.go('catalog')}catch(e){this.error=e.message}},
    cancelRemoval(){
      this.removalId = null
      this.removalError = ''
    },
    async deleteMaterial(unit){
      if(this.deleting || this.removalId !== unit.id) return
      const course = this.course
      this.deleting = true
      this.removalError = ''
      try{
        await api(`courses/${course.id}/materials/${unit.id}`, undefined, 'DELETE')
        course.units = course.units.filter(item => item.id !== unit.id)
        const card = this.courses.find(item => item.id === course.id)
        if(card) card.materials = course.units.filter(item => item.kind === 'material').length
        this.cancelRemoval()
      }catch(err){
        this.removalError = err.message
      }finally{
        this.deleting = false
      }
    },
    async save(e){
      if(this.busy)return
      this.error='';this.busy=true
      try{
        const fd=new FormData(e.target), data=Object.fromEntries(fd)
        if(fd.has('file')&&!fd.get('file').name)fd.delete('file')
        if(fd.get('file')?.size>10485760)throw Error('Максимальный размер файла — 10 МБ')
        const mode=this.modal
        if(mode==='login'||mode==='register'){
          if(mode==='register')data.consent=fd.has('consent')
          await api(mode,data);await this.refresh()
          const selected=this.courses.find(c=>c.id===this.pending)
          if(selected && (!this.isTeacher||selected.mine))await this.enter(selected);else this.home()
        }else if(mode==='course'){
          const c=await api('courses',data);this.courses=await api('courses');this.go('course/'+c.id)
        }else{
          if(mode==='unit'){fd.set('kind',this.tab==='Материалы'?'material':'task');await api('courses/'+this.course.id+'/units',fd)}
          if(mode==='submit')await api('tasks/'+this.target.id+'/submit',fd)
          if(mode==='review')await api('submissions/'+this.target.id+'/review',{score:Number(data.score),feedback:data.feedback})
          this.course=await api('courses/'+this.course.id);this.courses=await api('courses')
        }
        this.busy=false;this.close()
      }catch(err){this.error=err.message}finally{this.busy=false}
    },
    responses(u){return this.course.submissions.filter(s=>s.unit===u.id)},
    studentName(id){return this.course.students.find(s=>s.id===id)?.name},
    dateText(value){return new Date(value.length===10?value+'T12:00:00':value).toLocaleDateString('ru-RU',{day:'numeric',month:'short',year:'numeric',timeZone:'Europe/Moscow'})},
    overdue(u){return u.due<new Date().toLocaleDateString('sv-SE',{timeZone:'Europe/Moscow'})}
  }
}).mount('#app')
