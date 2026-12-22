import json,glob,re,subprocess,wave,os,sys
import numpy as np
W='/opt/MoonieXHQ/Work/bl-ep81'; R='/opt/MoonieXHQ/Agents/Core'; SR=48000
A=W+'/audio'; os.makedirs(A,exist_ok=True)
def run(*a): return subprocess.run(a,check=True,capture_output=True,text=True)
def ff(*a): return run('ffmpeg','-y','-hide_banner',*a)
def load(p):
    raw=subprocess.run(['ffmpeg','-v','error','-i',p,'-f','f32le','-ac','1','-ar',str(SR),'-'],check=True,capture_output=True).stdout
    return np.frombuffer(raw,np.float32).copy()
def save(p,x):
    with wave.open(p,'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((np.clip(x,-1,1)*32767).astype(np.int16).tobytes())
lines=[l.rstrip('\n').split('\t') for l in open(W+'/SCRIPT.tsv') if l.strip()]
SUBS=[['ออกทอง 0.1 lot','พอร์ต $100','ราคาสวนแค่ $5','เงินหายครึ่งพอร์ตเลยครับ'],
['หลายคนเลือก lot จากความรู้สึก','ทั้งที่มันคิดได้ก่อนกด','ใช้แค่ 3 ขั้น'],
['1) กำหนดก่อนว่าไม้นี้','ยอมเสียได้เท่าไร','เช่น 1% ของพอร์ต $1,000','ก็คือ $10'],
['2) ดูว่าจุดตัดขาดทุน','ห่างจากราคาเข้ากี่ดอลลาร์','สมมติว่า $5'],
['3) เอาเงินที่ยอมเสีย','หารด้วย (ระยะ × 100)','10 ÷ 500','ได้ 0.02 lot ครับ'],
['เลข 100 มาจาก','ทอง 1 lot ส่วนใหญ่ = 100 ออนซ์','ก่อนใช้สูตร','เปิดดู Contract Size ในแอปก่อน','เพราะบางบัญชีไม่เท่ากัน'],
['ลองเทียบกัน พอร์ต $1,000 เท่าเดิม','ออก 0.1 lot เสีย $50','ออก 0.02 lot เสียแค่ $10'],
['แต่ต้องรู้ไว้ ช่วงข่าวแรง','ราคาอาจกระโดดข้ามจุดตัดขาดทุน','แล้วเสียมากกว่าที่คิดได้'],
['เซฟคลิปนี้ไว้ แล้วลองคิดดู','พอร์ต $500 เสี่ยง 1%','ตัดขาดทุน $5','ควรออกกี่ lot คอมเมนต์มาครับ']]
def silences(p,dur):
    e=ff('-i',p,'-af','silencedetect=noise=-36dB:d=0.12','-f','null','-').stderr
    st=[float(x) for x in re.findall(r'silence_start: ([\d.]+)',e)]; en=[float(x) for x in re.findall(r'silence_end: ([\d.]+)',e)]
    return [(a,b) for a,b in zip(st,en) if a>0.3 and b<dur-0.3]
segs=[]
for take,idx in (('n1',range(0,5)),('n2',range(5,9))):
    src=[f for f in glob.glob(f'{W}/takes/{take}_Charon*') if f.rsplit('.',1)[-1] in ('wav','mp3')]
    assert len(src)==1,(take,src)
    x=load(src[0]); dur=len(x)/SR; sil=silences(src[0],dur)
    n=[len(lines[i][1].replace(' ','')) for i in idx]; cuts=[0.0]
    for k in range(1,len(n)):
        g=dur*sum(n[:k])/sum(n)
        cand=[(a,b) for a,b in sil if (a+b)/2>cuts[-1]+1 and abs((a+b)/2-g)<2.5]
        assert cand,(take,k,g,sil)
        a,b=max(cand,key=lambda s:(s[1]-s[0])-0.12*abs((s[0]+s[1])/2-g)); cuts.append((a+b)/2)
    cuts.append(dur)
    for k,i in enumerate(idx):
        p=f'{A}/l{i}.wav'; save(p,x[int(cuts[k]*SR):int(cuts[k+1]*SR)])
        print(lines[i][0],take,round(cuts[k],2),round(cuts[k+1],2),'chars/s',round(n[k]/(cuts[k+1]-cuts[k]),1))
        run(R+'/.venv/bin/python',R+'/tools/mypasakon_voice_master.py','pace','--input',p,'--output',f'{A}/p{i}.wav','--pace-mode','dead-air','--dead-air-gap-ms','25')
        segs.append(load(f'{A}/p{i}.wav'))
TL=[]; voice=[np.zeros(int(.08*SR),np.float32)]; t=.08
for i,((tag,_),s) in enumerate(zip(lines,segs)):
    gap=0.32 if i+1<len(lines) and (lines[i+1][0].startswith('STEP') or lines[i+1][0] in('CONTRACT','QUIZ')) else 0.18
    if i==len(lines)-1: gap=1.6
    d=len(s)/SR; chars=[len(c) for c in SUBS[i]]; acc=0; subs=[]
    for c,n in zip(SUBS[i],chars):
        acc+=n; subs.append({'end':round(t+d*acc/sum(chars),3),'text':c})
    subs[-1]['end']=round(t+d+gap,3)
    TL.append({'tag':tag[1:-1],'start':0 if i==0 else round(t,3),'end':round(t+d+gap,3),'subs':subs})
    voice+= [s,np.zeros(int(gap*SR),np.float32)]; t+=d+gap
v=np.concatenate(voice); N=len(v); tt=np.arange(N)/SR
json.dump({'lines':TL},open(W+'/tl.json','w'),ensure_ascii=False)
# own music bed: slow minor pad with a soft pulse
bed=np.zeros(N); chords=[(110,130.8,164.8),(87.3,110,130.8),(98,123.5,146.8),(82.4,98,123.5)]; bar=2.6
for k in range(int(N/SR/bar)+1):
    a=int(k*bar*SR); b=min(N,int((k+1)*bar*SR))
    if a>=N: break
    u=tt[a:b]-k*bar; env=np.minimum(1,u/.4)*np.minimum(1,np.maximum(0,bar-u)/.4)
    for f in chords[k%4]:
        for m,g in ((2,1),(4,.25)): bed[a:b]+=g*env*np.sin(2*np.pi*f*m*u)
    for j in range(4):
        v0=u-j*bar/4; on=v0>=0
        bed[a:b][on]+=1.4*np.exp(-v0[on]*14)*np.sin(2*np.pi*chords[k%4][0]*v0[on])
rms=lambda x:np.sqrt(np.mean(x**2))+1e-9
vr=rms(v[np.abs(v)>.02]); bed*=vr*10**(-22/20)/rms(bed)
bed*=np.minimum(1,(N/SR-tt)/1.2)
mix=v.astype(np.float64)+bed; rng=np.random.default_rng(81)
def add(at,s):
    a=int(at*SR); b=min(N,a+len(s)); mix[a:b]+=s[:b-a]
def whoosh():
    n=int(.34*SR); x=rng.standard_normal(n); x=np.convolve(x,np.ones(24)/24,'same'); return x*np.sin(np.linspace(0,np.pi,n))**2*vr*1.1
def tone(f,d,g):
    u=np.arange(int(d*SR))/SR; return np.sin(2*np.pi*f*u)*np.exp(-u*9/d*0.5)*np.minimum(1,u/.004)*vr*g
for c in TL[1:]: add(c['start']-.17,whoosh())
add(0.02,tone(70,.6,1.8))
by={c['tag']:c for c in TL}
for tag,frac,f in (('STEP-1',.6,1320),('STEP-3',.7,1320),('STEP-3',.7,1760),('COMPARE',.62,1100),('GAP',.6,330)):
    c=by[tag]; add(c['start']+(c['end']-c['start'])*frac,tone(f,.5,.45))
q=by['QUIZ']; d=q['end']-q['start']
for at in (q['start']+.05,q['start']+d*.62,q['start']+d*.84): add(at,tone(990,.25,.5))
mix*=min(1,.95/np.max(np.abs(mix)))
save(A+'/mix.wav',mix)
ff('-i',A+'/mix.wav','-af','loudnorm=I=-14:TP=-1.5:LRA=9','-ar','48000',A+'/master.wav')
print('total',round(N/SR,2),'s')
