import assistant,urllib.error,json,sqlite3,hashlib,hmac,secrets,os,re,time
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from http.cookies import SimpleCookie
HERE=os.path.dirname(os.path.abspath(__file__))
def db():
    c=sqlite3.connect(os.environ.get('DB',os.path.join(HERE,'data.db')),timeout=10); c.row_factory=sqlite3.Row; return c
def pw(p,salt=None):
    salt=salt or secrets.token_hex(16)
    return salt+'$'+hashlib.pbkdf2_hmac('sha256',p.encode(),salt.encode(),200000).hex()
def init():
    with db() as c:
        c.executescript('''
create table if not exists users(id integer primary key,role text,name text,phone text unique,parent text,gov text,grade int,pw text,nid_hash text unique,nid_last text,session text);
create table if not exists lessons(id integer primary key,grade int,title text,video text,free int);
create table if not exists codes(code text primary key,lesson int,used_by int);
create table if not exists secret(k text);
create table if not exists essays(id integer primary key,user int,lesson int,text text,correct int,n int,ne int,attempt int,done int);
create table if not exists limits(lesson int primary key,n int);
create table if not exists views(user int,lesson int,n int,primary key(user,lesson));
create table if not exists notices(id integer primary key,user int,text text);
create table if not exists durations(item int primary key,days int);
create table if not exists starts(user int,item int,at real,primary key(user,item));
create table if not exists discounts(user int primary key,pct int);
create table if not exists booklets(id integer primary key,grade int,title text,price int);
create table if not exists orders(id integer primary key,user int,booklet int,address text,status text);
create table if not exists pdfs(lesson int primary key,data text);
create table if not exists hw(lesson int primary key,q text);
create table if not exists answers(id integer primary key,user int,lesson int,answer text,mark int,note text,unique(user,lesson));
create table if not exists plans(id integer primary key,grade int,title text,price int);
create table if not exists plan_lessons(plan int,lesson int,primary key(plan,lesson));
create table if not exists perms(user int primary key,p text);
create table if not exists exams(lesson int primary key,pass int,q text);
create table if not exists attempts(user int,lesson int,pct int);
create table if not exists prices(lesson int primary key,price int);
create table if not exists pays(id integer primary key,user int,lesson int,price int,method text,sender text,img text,status text);
create table if not exists settings(k text primary key,v text);''')
        if not c.execute('select 1 from secret').fetchone(): c.execute('insert into secret values(?)',(secrets.token_hex(32),))
        if not c.execute("select 1 from users where role='teacher'").fetchone():
            p=os.environ.get('TEACHER_PASSWORD') or secrets.token_urlsafe(9)
            c.execute("insert into users(role,name,phone,pw) values('teacher','المدرس','01000000000',?)",(pw(p),))
            print('Teacher login: 01000000000 /',p,flush=True)
class Err(Exception): pass
def need(x,msg):
    if not x: raise Err(msg)
fails={}
TRIES=3
PERMS={'payments':['decide'],'students':['kick','reset','setpass'],'content':['lesson','exam','homework','mark','pdf','booklet','order','essay','limit']}
def lessons(c,u):
    rows=c.execute("select l.*, l.free or exists(select 1 from codes where used_by=? and (lesson=l.id or -lesson in(select plan from plan_lessons where lesson=l.id))) or exists(select 1 from pays where user=? and (lesson=l.id or -lesson in(select plan from plan_lessons where lesson=l.id)) and status='approved') as open, (select price from prices where lesson=l.id) as price, exists(select 1 from pays where lesson=l.id and user=? and status='pending') as pending from lessons l where grade=? order by id",(u['id'],u['id'],u['id'],u['grade'])).fetchall()
    out=[]; blocked=False
    for r in rows:
        l=dict(r); l['open']=bool(l['open']); l['wait']=l['open'] and blocked
        if l['wait']: l['open']=False
        ex=c.execute('select * from exams where lesson=?',(l['id'],)).fetchone()
        if ex:
            n,best=c.execute('select count(*),max(pct) from attempts where user=? and lesson=?',(u['id'],l['id'])).fetchone()
            passed=best is not None and best>=ex['pass']
            l['exam']={'best':best,'passed':passed,'left':max(0,TRIES-n),'q':[],'waiting':bool(c.execute('select 1 from essays where user=? and lesson=? and done=0',(u['id'],l['id'])).fetchone())}
            if l['open'] and not passed and n<TRIES and not l['exam']['waiting']: l['exam']['q']=[{'t':q['t'],'o':q['o']} for q in json.loads(ex['q'])]
            if (l['open'] or l['wait']) and not passed: blocked=True
        h=c.execute('select q from hw where lesson=?',(l['id'],)).fetchone()
        if h and l['open']:
            a=c.execute('select answer,mark,note from answers where user=? and lesson=?',(u['id'],l['id'])).fetchone()
            l['hw']={'q':h[0],'done':dict(a) if a else None}
        l['pdf']=l['open'] and bool(c.execute('select 1 from pdfs where lesson=?',(l['id'],)).fetchone())
        lim=c.execute('select n from limits where lesson=?',(l['id'],)).fetchone()
        if lim and l['open']:
            seen=c.execute('select n from views where user=? and lesson=?',(u['id'],l['id'])).fetchone()
            l['views_left']=max(0,lim[0]-(seen[0] if seen else 0)); l['video']=None
        if not l['open']: l['video']=None
        out.append(l)
    return out
def discounted(c,uid,price):
    r=c.execute('select pct from discounts where user=?',(uid,)).fetchone()
    return round(price*(100-r[0])/100) if price and r else price
def start(c,uid,item):
    c.execute('insert or replace into starts values(?,?,?)',(uid,item,time.time()))
def expire(c,uid):
    for r in c.execute('select s.item from starts s join durations d on d.item=s.item where s.user=? and s.at+d.days*86400<?',(uid,time.time())).fetchall():
        c.execute("update pays set status='expired' where user=? and lesson=? and status='approved'",(uid,r[0]))
        c.execute('update codes set used_by=-used_by where used_by=? and lesson=?',(uid,r[0]))
        c.execute('delete from starts where user=? and item=?',(uid,r[0]))
def notify(c,uid,text):
    c.execute('insert into notices(user,text) values(?,?)',(uid,text))
def board(c,grade):
    return [dict(r) for r in c.execute('select u.id,u.name,sum(b) as points from (select user,lesson,max(pct) b from attempts group by user,lesson) a join users u on u.id=a.user where u.grade=? group by u.id order by points desc',(grade,))]
def api(c,path,d,u):
    s=lambda k:str(d.get(k,'')).strip()
    def num(k):
        need(s(k).isdigit(),'اختار قيمة صحيحة'); return int(s(k))
    if path=='register':
        phone,parent,grade=s('phone'),s('parent'),num('grade')
        need(len(s('name').split())>=3,'اكتب الاسم ثلاثي على الأقل')
        need(all(re.fullmatch(r'01[0125][0-9]{8}',x) for x in (phone,parent)),'رقم الموبايل غير صحيح')
        need(phone!=parent,'رقم ولي الأمر لازم يكون مختلف')
        need(grade in (1,2,3),'اختار الصف')
        need(len(s('password'))>=8,'كلمة المرور 8 حروف على الأقل')
        h=last=None
        if grade==3:
            need(re.fullmatch(r'[23][0-9]{13}',s('nid')),'الرقم القومي 14 رقم')
            key=c.execute('select k from secret').fetchone()[0]
            h=hmac.new(key.encode(),s('nid').encode(),'sha256').hexdigest(); last=s('nid')[-4:]
        try: c.execute("insert into users(role,name,phone,parent,gov,grade,pw,nid_hash,nid_last) values('student',?,?,?,?,?,?,?,?)",(s('name'),phone,parent,s('gov'),grade,pw(s('password')),h,last))
        except sqlite3.IntegrityError: raise Err('الحساب مسجل قبل كده')
        return {}
    if path=='login':
        n,t=fails.get(s('phone'),(0,0))
        need(n<5 or time.time()-t>600,'محاولات كتير، جرب بعد 10 دقايق')
        r=c.execute('select * from users where phone=?',(s('phone'),)).fetchone()
        if not r or not hmac.compare_digest(pw(s('password'),r['pw'].split('$')[0]),r['pw']):
            fails[s('phone')]=(n+1,time.time()); raise Err('الرقم أو كلمة المرور غلط')
        fails.pop(s('phone'),None)
        tok=secrets.token_urlsafe(32)
        q='update users set session=? where id=?'+(" and session is null" if r['role']=='student' else '')
        need(c.execute(q,(tok,r['id'])).rowcount,'الحساب مفتوح على جهاز تاني. سجّل خروج منه الأول')
        return {'_token':tok}
    if path=='public':
        r=c.execute("select v from settings where k='intro'").fetchone()
        return {'intro':r[0] if r else '','plans':[dict(x) for x in c.execute('select grade,title,price from plans order by grade')],
          'free':[dict(x) for x in c.execute('select grade,title,video from lessons where free=1 order by grade')]}
    need(u,'سجّل الدخول')
    if u['role']=='student': expire(c,u['id'])
    if path=='logout':
        c.execute('update users set session=null where id=?',(u['id'],)); return {'_token':''}
    teacher=u['role']=='teacher'; staff=u['role']!='student'
    row=c.execute('select p from perms where user=?',(u['id'],)).fetchone()
    mine=set(row[0].split(',')) if row else set()
    can=[a for k,v in PERMS.items() if k in mine for a in v]
    if path=='home':
        out={'name':u['name'],'role':u['role']}
        r=c.execute("select v from settings where k='numbers'").fetchone(); out['numbers']=r[0] if r else ''
        if staff: out['pays']=[dict(r) for r in c.execute("select p.id,p.price,p.method,p.sender,p.img,u.name,coalesce(l.title,n.title) as title from pays p join users u on u.id=p.user left join lessons l on l.id=p.lesson left join plans n on n.id=-p.lesson where status='pending'")]
        if staff:
            out['lessons']=[dict(r) for r in c.execute('select * from lessons order by grade,id')]
            out['students']=[dict(r) for r in c.execute("select id,name,phone,parent,grade,nid_last,session is not null as online from users where role='student'")]
            for st in out['students']:
                st['stuck']=[dict(r) for r in c.execute('select l.id,l.title from attempts a join lessons l on l.id=a.lesson join exams e on e.lesson=l.id where a.user=? group by l.id having count(*)>=? and max(a.pct)<min(e.pass)',(st['id'],TRIES))]
        else:
            out['lessons']=lessons(c,u); b=board(c,u['grade'])
            out['top']=[{'name':r['name'],'points':r['points']} for r in b[:10]]
            out['rank']=next((n for n,r in enumerate(b,1) if r['id']==u['id']),None)
        if staff: out['answers']=[dict(r) for r in c.execute('select a.id,a.answer,u.name,l.title,h.q from answers a join users u on u.id=a.user join lessons l on l.id=a.lesson join hw h on h.lesson=a.lesson where a.mark is null')]
        if staff:
            for st in out['students']:
                ex=c.execute('select l.title,max(a.pct) from attempts a join lessons l on l.id=a.lesson where a.user=? group by l.id',(st['id'],)).fetchall()
                hw=c.execute('select l.title,a.mark from answers a join lessons l on l.id=a.lesson where a.user=?',(st['id'],)).fetchall()
                lines=[f'تقرير الطالب {st["name"]}']+[f'امتحان {t}: '+('مستني التصحيح' if p is None else f'{p}%') for t,p in ex]+[f'واجب {t}: '+('مستني التصحيح' if m is None else f'{m} من 100') for t,m in hw]
                st['report']='\n'.join(lines if len(lines)>1 else lines+['لسه ماحلش أي امتحان أو واجب'])
        if staff: out['essays']=[dict(r) for r in c.execute('select e.id,e.text,u.name,l.title from essays e join users u on u.id=e.user join lessons l on l.id=e.lesson where e.done=0')]
        if u['role']=='assistant':
            if 'content' not in mine: out['essays']=[]
            if 'content' not in mine: out['answers']=[]
            out['can']=can
            if 'payments' not in mine: out['pays']=[]
            if 'students' not in mine: out['students']=[]
        if teacher: out['assistants']=[dict(r) for r in c.execute("select u.id,u.name,u.phone,p.p from users u join perms p on p.user=u.id where u.role='assistant'")]
        if u['role']=='student':
            out['phone']=u['phone']
            out['notices']=[r[0] for r in c.execute('select text from notices where user=? order by id desc limit 5',(u['id'],))]
            out['booklets']=[dict(r) for r in c.execute('select * from booklets where grade=?',(u['grade'],))]
            out['orders']=[dict(r) for r in c.execute('select b.title,o.status from orders o join booklets b on b.id=o.booklet where o.user=?',(u['id'],))]
            out['plans']=[dict(r) for r in c.execute("select n.*,(select count(*) from plan_lessons where plan=n.id) as count,coalesce((select 'approved' from codes where used_by=? and lesson=-n.id),(select status from pays where user=? and lesson=-n.id and status in ('pending','approved'))) as state from plans n where grade=?",(u['id'],u['id'],u['grade']))]
        else: out['plans']=[dict(r) for r in c.execute('select * from plans')]
        if u['role']=='student':
            for x in out['lessons']+out['plans']: x['price']=discounted(c,u['id'],x['price'])
        elif teacher or 'content' in mine:
            out['orders']=[dict(r) for r in c.execute("select o.id,o.address,o.status,u.name,u.phone,b.title,b.price from orders o join users u on u.id=o.user join booklets b on b.id=o.booklet where o.status!='delivered'")]
        return out
    if path=='redeem' and not staff:
        k='code%d'%u['id']; n,t=fails.get(k,(0,0))
        need(n<10 or time.time()-t>600,'محاولات كتير، جرب بعد 10 دقايق')
        fails[k]=(n+1 if time.time()-t<=600 else 1,time.time())
        q='update codes set used_by=? where code=? and used_by is null and (lesson in(select id from lessons where grade=?) or -lesson in(select id from plans where grade=?)) and lesson not in(select lesson from codes where used_by=?)'
        need(c.execute(q,(u['id'],s('code').upper(),u['grade'],u['grade'],u['id'])).rowcount,'الكود غير صالح لصفك أو مستخدم')
        start(c,u['id'],c.execute('select lesson from codes where code=?',(s('code').upper(),)).fetchone()[0])
        return {}
    if path=='getpdf':
        if not staff: need(any(x['id']==num('lesson') and x['pdf'] for x in lessons(c,u)),'الملف غير متاح')
        r=c.execute('select data from pdfs where lesson=?',(num('lesson'),)).fetchone(); need(r,'مفيش ملف')
        return {'data':r[0]}
    if path=='buy' and not staff:
        b=c.execute('select id from booklets where id=? and grade=?',(num('booklet'),u['grade'])).fetchone()
        need(b and 10<=len(s('address'))<=300,'اكتب العنوان بالتفصيل')
        need(not c.execute("select 1 from orders where user=? and booklet=? and status!='delivered'",(u['id'],b[0])).fetchone(),'طلبتها قبل كده')
        c.execute("insert into orders(user,booklet,address,status) values(?,?,?,'new')",(u['id'],b[0],s('address'))); return {}
    if path=='answer' and not staff:
        l=next((x for x in lessons(c,u) if x['id']==num('lesson')),None)
        need(l and l.get('hw') and not l['hw']['done'] and 0<len(s('answer'))<=3000,'اكتب إجابتك (مرة واحدة)')
        c.execute('insert into answers(user,lesson,answer) values(?,?,?)',(u['id'],l['id'],s('answer'))); return {}
    if path=='submit' and not staff:
        l=next((x for x in lessons(c,u) if x['id']==num('lesson')),None)
        need(l and l.get('exam') and l['exam']['q'],'الامتحان غير متاح')
        q=json.loads(c.execute('select q from exams where lesson=?',(l['id'],)).fetchone()[0])
        right=sum(bool(x['o']) and s('q%d'%i)==str(x['c']) for i,x in enumerate(q))
        essays=[(x['t'],s('q%d'%i)) for i,x in enumerate(q) if not x['o']]
        need(all(0<len(a)<=3000 for _,a in essays),'جاوب على السؤال المقالي')
        pct=None if essays else round(100*right/len(q))
        row=c.execute('insert into attempts values(?,?,?)',(u['id'],l['id'],pct)).lastrowid
        if essays: c.execute('insert into essays(user,lesson,text,correct,n,ne,attempt,done) values(?,?,?,?,?,?,?,0)',(u['id'],l['id'],'\n\n'.join(t+'\n'+a for t,a in essays),right,len(q),len(essays),row))
        return {'pct':pct} if pct is not None else {'waiting':True}
    if path=='watch' and not staff:
        l=next((x for x in lessons(c,u) if x['id']==num('lesson')),None)
        need(l and l['open'] and l.get('views_left'),'خلصت مرات المشاهدة')
        c.execute('insert into views values(?,?,1) on conflict(user,lesson) do update set n=n+1',(u['id'],l['id']))
        return {'video':c.execute('select video from lessons where id=?',(l['id'],)).fetchone()[0]}
    if path=='mypass':
        need(len(s('password'))>=8,'كلمة المرور 8 حروف على الأقل')
        c.execute('update users set pw=? where id=?',(pw(s('password')),u['id'])); return {}
    if path=='pay' and not staff:
        if d.get('plan'):
            p=c.execute('select * from plans where id=? and grade=?',(num('plan'),u['grade'])).fetchone()
            need(p and not c.execute("select 1 from pays where user=? and lesson=? and status in ('pending','approved')",(u['id'],-p['id'])).fetchone(),'الاشتراك غير متاح')
            l={'id':-p['id'],'price':p['price']}
        else:
            l=next((x for x in lessons(c,u) if x['id']==num('lesson')),None)
            need(l and l['price'] and not l['open'] and not l['wait'] and not l['pending'],'الحصة غير متاحة للدفع')
        need(s('method') in ('InstaPay','Vodafone Cash') and 5<=len(s('sender'))<=50,'اكتب الرقم أو الحساب المحول منه')
        m=re.fullmatch(r'data:image/(png|jpeg);base64,([A-Za-z0-9+/=]+)',s('img'))
        need(m and len(s('img'))<2800000 and m[2].startswith(('iVBOR','/9j/')),'ارفع صورة PNG أو JPG أقل من 2 ميجا')
        c.execute("insert into pays(user,lesson,price,method,sender,img,status) values(?,?,?,?,?,?,'pending')",(u['id'],l['id'],discounted(c,u['id'],l['price']),s('method'),s('sender'),s('img')))
        return {}
    need(teacher or (u['role']=='assistant' and path in can),'غير مسموح')
    if path=='pdf':
        need(c.execute('select 1 from lessons where id=?',(num('lesson'),)).fetchone(),'اختار الحصة')
        need(s('file').startswith('data:application/pdf;base64,JVBER'),'ارفع ملف PDF أقل من 5 ميجا')
        c.execute('insert or replace into pdfs values(?,?)',(num('lesson'),s('file'))); return {}
    if path=='booklet':
        need(s('title') and num('grade') in (1,2,3) and 0<num('price')<100000,'اكتب الاسم والسعر')
        c.execute('insert into booklets(grade,title,price) values(?,?,?)',(num('grade'),s('title'),num('price'))); return {}
    if path=='order':
        need(s('status') in ('shipped','delivered'),'حالة غير صحيحة')
        c.execute('update orders set status=? where id=?',(s('status'),num('id'))); return {}
    if path=='grant':
        plan=s('item').startswith('p'); i=int(s('item').lstrip('p') or 0)
        need(c.execute("select 1 from users where id=? and role='student'",(num('id'),)).fetchone() and c.execute('select 1 from %s where id=?'%('plans' if plan else 'lessons'),(i,)).fetchone(),'اختار طالب وحصة')
        c.execute("insert into pays(user,lesson,price,method,status) values(?,?,0,'exempt','approved')",(num('id'),-i if plan else i)); start(c,num('id'),-i if plan else i); return {}
    if path=='discount':
        need(c.execute("select 1 from users where id=? and role='student'",(num('id'),)).fetchone() and 0<=num('pct')<=90,'الخصم من 0 إلى 90. للمجاني استخدم الإعفاء')
        c.execute('insert or replace into discounts values(?,?)',(num('id'),num('pct'))); return {}
    if path=='intro':
        c.execute("insert or replace into settings values('intro',?)",(s('text')[:2000],)); return {}
    if path=='duration':
        plan=s('item').startswith('p'); i=int(s('item').lstrip('p') or 0)
        need(c.execute('select 1 from %s where id=?'%('plans' if plan else 'lessons'),(i,)).fetchone() and 0<num('days')<=730,'المدة من يوم إلى 730')
        c.execute('insert or replace into durations values(?,?)',(-i if plan else i,num('days'))); return {}
    if path=='essay':
        x=c.execute('select * from essays where id=? and done=0',(num('id'),)).fetchone()
        need(x and 0<=num('mark')<=100,'الدرجة من 0 إلى 100')
        pct=round((x['correct']*100+num('mark')*x['ne'])/x['n'])
        c.execute('update attempts set pct=? where rowid=?',(pct,x['attempt'])); c.execute('update essays set done=1 where id=?',(x['id'],))
        notify(c,x['user'],f'امتحانك اتصحح: {pct}%'); return {}
    if path=='limit':
        need(c.execute('select 1 from lessons where id=?',(num('lesson'),)).fetchone() and 0<num('n')<=100,'عدد من 1 إلى 100')
        c.execute('insert or replace into limits values(?,?)',(num('lesson'),num('n'))); return {}
    if path=='homework':
        need(c.execute('select 1 from lessons where id=?',(num('lesson'),)).fetchone() and 0<len(s('text'))<=3000,'اكتب أسئلة الواجب')
        c.execute('insert or replace into hw values(?,?)',(num('lesson'),s('text'))); return {}
    if path=='mark':
        need(0<=num('mark')<=100,'الدرجة من 0 إلى 100')
        c.execute('update answers set mark=?,note=? where id=?',(num('mark'),s('note')[:500],num('id')))
        for r in c.execute('select user from answers where id=?',(num('id'),)).fetchall(): notify(c,r[0],'واجبك اتصحح: %d من 100'%num('mark'))
        return {}
    if path=='setpass':
        need(len(s('password'))>=8,'كلمة المرور 8 حروف على الأقل')
        need(c.execute("update users set pw=?,session=null where id=? and role='student'",(pw(s('password')),num('id'))).rowcount,'الطالب غير موجود'); return {}
    if path=='assistant':
        need(s('name') and re.fullmatch(r'01[0125][0-9]{8}',s('phone')) and len(s('password'))>=8,'اكتب الاسم ورقم صحيح وباسورد 8 حروف')
        p=','.join(k for k in PERMS if d.get(k))
        try: i=c.execute("insert into users(role,name,phone,pw) values('assistant',?,?,?)",(s('name'),s('phone'),pw(s('password')))).lastrowid
        except sqlite3.IntegrityError: raise Err('الرقم مسجل قبل كده')
        c.execute('insert or replace into perms values(?,?)',(i,p)); return {}
    if path=='remove_assistant':
        if c.execute("delete from users where id=? and role='assistant'",(num('id'),)).rowcount: c.execute('delete from perms where user=?',(num('id'),))
        return {}
    if path=='price':
        need(c.execute('select 1 from lessons where id=?',(num('lesson'),)).fetchone() and 0<num('price')<100000,'سعر غير صحيح')
        c.execute('insert or replace into prices values(?,?)',(num('lesson'),num('price'))); return {}
    if path=='delete_lesson':
        i=num('lesson')
        need(not c.execute('select 1 from codes where lesson=? and used_by is not null union select 1 from pays where lesson=? and status!=?',(i,i,'rejected')).fetchone(),'فيه طلاب دافعين أو مستنيين على الحصة دي')
        need(not c.execute("select 1 from pays p join plan_lessons x on x.plan=-p.lesson where x.lesson=? and p.status!='rejected'",(i,)).fetchone(),'الحصة ضمن اشتراك فيه طلاب')
        c.execute('delete from plan_lessons where lesson=?',(i,))
        for t in ('essays','limits','views','pdfs','hw','answers','exams','attempts','prices','codes','pays'): c.execute(f'delete from {t} where lesson=?',(i,))
        c.execute('delete from durations where item=?',(i,)); c.execute('delete from starts where item=?',(i,))
        c.execute('delete from lessons where id=?',(i,)); return {}
    if path=='apikey':
        need(s('key').startswith('sk-ant-') and len(s('key'))<300,'المفتاح غير صحيح')
        c.execute("insert or replace into settings values('apikey',?)",(s('key'),)); return {}
    if path=='chat':
        r=c.execute("select v from settings where k='apikey'").fetchone()
        need(r,'حط مفتاح Claude API الأول'); need(0<len(s('text'))<2000,'اكتب رسالة')
        try: return assistant.run(c,r[0],s('text'),lambda name,a:api(c,name,a,u),bool(d.get('auto')))
        except urllib.error.HTTPError as e: raise Err(f'Claude API رفض الطلب ({e.code}). راجع المفتاح والرصيد')
        except OSError: raise Err('مش قادر أوصل لـ Claude API')
    if path=='approve':
        item=assistant.pending.pop(s('id'),None); need(item,'الطلب انتهى')
        api(c,item[0],item[1],u); assistant.notes.append('المدرس وافق ونفذ: '+item[0]); return {}
    if path=='plan':
        need(s('title') and num('grade') in (1,2,3) and 0<num('price')<100000,'اكتب الاسم والسعر')
        c.execute('insert into plans(grade,title,price) values(?,?,?)',(num('grade'),s('title'),num('price'))); return {}
    if path=='plan_add':
        need(c.execute('select 1 from plans n join lessons l on l.grade=n.grade where n.id=? and l.id=?',(num('plan'),num('lesson'))).fetchone(),'الحصة لازم تكون من نفس الصف')
        c.execute('insert or ignore into plan_lessons values(?,?)',(num('plan'),num('lesson'))); return {}
    if path=='numbers':
        c.execute("insert or replace into settings values('numbers',?)",(s('numbers')[:200],)); return {}
    if path=='decide':
        need(s('status') in ('approved','rejected'),'حالة غير صحيحة')
        c.execute("update pays set status=? where id=? and status='pending'",(s('status'),num('id'))); r=c.execute("select user,lesson from pays where id=? and status='approved'",(num('id'),)).fetchone()
        if r: start(c,r[0],r[1])
        for p in c.execute('select user,status from pays where id=?',(num('id'),)).fetchall(): notify(c,p[0],'طلب الدفع '+('اتقبل' if p[1]=='approved' else 'اترفض'))
        return {}
    if path=='exam':
        need(c.execute('select 1 from lessons where id=?',(num('lesson'),)).fetchone() and 1<=num('pass')<=100,'درجة النجاح من 1 إلى 100')
        q=[]
        for block in re.split(r'\n\s*\n',s('text').replace('\r','')):
            t,*o=[x.strip() for x in block.strip().split('\n')]
            right=[i for i,x in enumerate(o) if x.startswith('*')]
            need(t and (not o or (len(o)>=2 and len(right)==1)),'كل سؤال محتاج اختيارين على الأقل وإجابة واحدة بنجمة')
            q.append({'t':t,'o':[x.lstrip('*').strip() for x in o],'c':right[0] if right else None})
        c.execute('insert or replace into exams values(?,?,?)',(num('lesson'),num('pass'),json.dumps(q,ensure_ascii=False)))
        return {}
    if path=='reset':
        for t in ('attempts','essays'): c.execute(f'delete from {t} where user=? and lesson=?',(num('id'),num('lesson')))
        return {}
    if path=='lesson':
        need(s('title') and s('video').startswith('https://') and num('grade') in (1,2,3),'اكتب العنوان ورابط https')
        c.execute('insert into lessons(grade,title,video,free) values(?,?,?,?)',(num('grade'),s('title'),s('video'),int(bool(d.get('free')))))
        return {}
    if path=='codes':
        plan=s('lesson').startswith('p'); i=int(s('lesson').lstrip('p') or 0)
        need(c.execute('select 1 from %s where id=?'%('plans' if plan else 'lessons'),(i,)).fetchone() and 0<num('count')<=200,'عدد من 1 إلى 200')
        new=['MN-'+secrets.token_hex(5).upper() for _ in range(num('count'))]
        c.executemany('insert into codes(code,lesson) values(?,?)',[(x,-i if plan else i) for x in new])
        return {'codes':new}
    if path=='kick':
        c.execute("update users set session=null where id=? and role='student'",(num('id'),)); return {}
    raise Err('غير موجود')
class H(BaseHTTPRequestHandler):
    def send(self,code,body,ctype,cookie=None):
        self.send_response(code); self.send_header('Content-Type',ctype+'; charset=utf-8'); self.send_header('Content-Length',str(len(body)))
        if cookie is not None:
            self.send_header('Set-Cookie',f'sid={cookie}; HttpOnly; SameSite=Strict; Path=/; Max-Age={2592000 if cookie else 0}'+('; Secure' if os.environ.get('HTTPS') else ''))
        self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        self.send(200,open(os.path.join(HERE,'index.html'),'rb').read(),'text/html')
    def do_POST(self):
        try:
            need(self.headers.get('Content-Type')=='application/json','طلب غير صحيح')
            n=int(self.headers.get('Content-Length',0)); need(0<=n<{'/api/pay':3000000,'/api/pdf':7000000}.get(self.path,10000),'طلب كبير')
            d=json.loads(self.rfile.read(n) or b'{}'); need(isinstance(d,dict),'طلب غير صحيح')
            m=SimpleCookie(self.headers.get('Cookie','')).get('sid')
            c=db()
            try:
                with c:
                    u=m and m.value and c.execute('select * from users where session=?',(m.value,)).fetchone()
                    out=api(c,self.path.removeprefix('/api/'),d,u)
            finally: c.close()
            tok=out.pop('_token',None)
            self.send(200,json.dumps(out).encode(),'application/json',tok)
        except (Err,ValueError) as e:
            self.send(400,json.dumps({'error':str(e)}).encode(),'application/json')
if __name__=='__main__':
    init(); port=int(os.environ.get('PORT',8000)); print('http://localhost:%d'%port,flush=True)
    ThreadingHTTPServer(('0.0.0.0',port),H).serve_forever()
