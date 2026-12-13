"""Join checked intervals without shifting their playhead positions."""
from array import array
import math
import sys
import wave
from media import FF_LOCAL, seconds


def check_joins(plan, edits):
    from timeline import allowed, label
    fps, shots = plan["fps"], plan["shots"]
    w,h = plan["width"],plan["height"]
    for i,(s,edit) in enumerate(zip(shots,edits)):
        src = plan["sources"][s["src"]]
        m = src["meta"]
        s.update(enter=None, leave=None, pre=0, post=0, fade_in=0, fade_out=0,
                 lock=None, details=[], ease=round(seconds(edit.get("ease",0))*fps))
        if s["ease"] and (not s["zooms"] or s["ease"]<2 or w*m["height"] != h*m["width"]):
            raise ValueError(f"{s['id']} 缓动放大要求至少两帧、存在 focus 且输出和输入画幅等比")
        if any((t-f)<2*s["ease"] for f,t,_,_ in s["zooms"]):
            raise ValueError(f"{s['id']} 放大时间不足以完成缓动")
        if "lock_at" in edit:
            lock = round(seconds(edit["lock_at"])*fps)
            if not s["first"] < lock < s["stop"] or s["stop"]-lock > 3*fps:
                raise ValueError("局部定格需在镜头内，最长 3 秒")
            s["lock"] = lock-s["first"]
        for d in edit.get("detail",[]):
            allowed(d,"in out box scale place why",s["id"])
            f,t = [round(seconds(d[k])*fps)-s["first"] for k in ("in","out")]
            x,y,rw,rh=d["box"]
            px,py=d["place"]
            scale=d["scale"]
            if not 0<=f<t<=s["stop"]-s["first"] or t-f<4 or any(
                type(k) is not int or k<0 or k%2 for k in [x,y,rw,rh,px,py]) or (
                type(scale) is not int or not 1<=scale<=8 or min(rw,rh)<4 or x+rw>m["width"]
                or y+rh>m["height"] or px+scale*rw+8>w or py+scale*rh+8>h):
                raise ValueError(f"{s['id']} 局部画面超出界限")
            s["details"].append([f,t,d["box"],scale,d["place"],label(d["why"])])
        transition=edit.get("transition")
        if transition is None:
            continue
        if i==0:
            raise ValueError("首个镜头没有上一段")
        prev=shots[i-1]
        prev_src=plan["sources"][prev["src"]]
        allowed(transition,"kind duration lead tail why",s["id"])
        kind=transition["kind"]
        label(transition["why"])
        half=round(seconds(transition.get("duration",0))*fps/2)
        if kind not in ("match","mix","blur","dip") or ((kind=="match")!=(half==0)) or half>fps:
            raise ValueError("match 使用零画面过渡，mix / blur / dip 使用不超过 2 秒的画面过渡")
        lead,tail=(round(seconds(transition.get(k,0))*48000) for k in ("lead","tail"))
        if max(lead,tail)>96000:
            raise ValueError("声音提前或延后不可超过两秒")
        extra=half/fps if kind in ("mix","blur") else 0
        if (s["first"]/fps-max(lead/48000,extra)<src["lo"]-1e-7
            or prev["stop"]/fps+max(tail/48000,extra)>prev_src["hi"]+1e-7):
            raise ValueError(f"{s['id']} 转场会读取可用区间外的内容")
        if extra and (prev["lock"] or any(t>prev["stop"]-prev["first"]-half for _,t,*_ in prev["zooms"]+prev["details"])
                or any(f<half for f,*_ in s["zooms"]+s["details"])):
            raise ValueError(f"{s['id']} 叠化范围不能跨过定格或局部放大，改用声音承接或移开效果")
        if extra and src["meta"]["id"]==prev_src["meta"]["id"] and (
            0<=s["first"]-prev["stop"]<half*2):
            raise ValueError(f"{s['id']} 同源素材间隔过短，合并或缩短叠化")
        prev.update(leave=(kind,half,s["src"],s["first"]-half),post=tail,fade_out=lead+tail)
        s.update(enter=(kind,half,prev["src"],prev["stop"]),pre=lead,fade_in=lead+tail)
    for s in shots:
        a,b=(j[1] if j else 0 for j in [s["enter"],s["leave"]])
        live=s["stop"]-s["first"]
        if a+b >= live or s["fade_in"]+s["fade_out"] >= round(live*48000/fps):
            raise ValueError(f"{s['id']} 转场超过镜头长度")
        s["wav_len"]=s["samples"]+s["pre"]+s["post"]
        active = s["wav_len"] - round(s["hold"]*48000/fps)
        s["audio_start_fade"] = s["fade_in"] or min(384, active//4)
        s["audio_end_fade"] = s["fade_out"] or min(5760 if s["hold"] else 480, active//3)


def zoom(source, fit, s, plan, src):
    w,h,fps = plan["width"],plan["height"],plan["fps"]
    z=s["zooms"]
    n=s["ease"]
    if n:
        # A half-cosine ramp in each direction. Source coordinates are fixed at maximum zoom.
        iw,ih = src["meta"]["width"],src["meta"]["height"]
        amounts, ax, ay = ["1"],["0"],["0"]
        for start,stop,(x,y,cw,ch),_ in z:
            progress = f"max(0,min(1,min((in-{start})/{n},({stop-1}-in)/{n})))"
            amounts.append(f"({iw}/{cw}-1)*(1-cos(PI*{progress}))/2")
            active=f"between(in,{start},{stop-1})"
            ax.append(f"({x}/{max(1,iw-cw)})*(iw-iw/zoom)*{active}")
            ay.append(f"({y}/{max(1,ih-ch)})*(ih-ih/zoom)*{active}")
        return (source+f",zoompan=z='{'+'.join(amounts)}':x='{'+'.join(ax)}':"
                f"y='{'+'.join(ay)}':d=1:s={w}x{h}:fps={fps},setsar=1")
    if not z:
        return source+","+fit
    parts=[source+f",split={len(z)+1}[base]"+"".join(f"[z{i}]" for i in range(len(z))),
           f"[base]{fit}[v0]"]
    for i,(start,stop,(x,y,cw,ch),_) in enumerate(z):
        parts += [f"[z{i}]crop={cw}:{ch}:{x}:{y},scale={w}:{h}:flags=lanczos,setsar=1[b{i}]",
                  f"[v{i}][b{i}]overlay=x=0:y=0:enable='between(n,{start},{stop-1})':"
                  f"shortest=1:format=yuv420[v{i+1}]"]
    return ";".join(parts)+f";[v{len(z)}]null"


def visual(source,fit,s,plan,src,inputs):
    fps=plan["fps"]
    count=s["stop"]-s["first"]
    if s["lock"]:
        source+=f",trim=end_frame={s['lock']},tpad=stop_mode=clone:stop={count-s['lock']}"
    if s["details"]:
        branches="".join(f"[r{j}]" for j in range(len(s["details"])))
        source+=f",split={len(s['details'])+1}[full]{branches};[full]null"
    v=zoom(source,fit,s,plan,src)
    for i,(a,b,(x,y,w,h),scale,(px,py),_) in enumerate(s["details"]):
        fade=max(1,min(round(.10*fps),(b-a)//3))
        v+=(f"[pic{i}];[r{i}]crop={w}:{h}:{x}:{y},scale={w*scale}:{h*scale}:flags=lanczos,setsar=1,"
             f"unsharp=5:5:.75:3:3:.25,format=yuva420p,pad=iw+8:ih+8:4:4:color=black@0.65,"
             f"fade=t=in:s={a}:n={fade}:alpha=1,fade=t=out:s={b-fade}:n={fade}:alpha=1[d{i}];"
             f"[pic{i}][d{i}]overlay=x={px}:y={py}:enable='between(n,{a},{b-1})':format=yuv420:shortest=1")
    ii=0
    for entering,side in [(True,s["enter"]),(False,s["leave"])]:
        if not side or side[0]=="match":
            continue
        kind,n,ref,first=side
        if kind=="dip":
            v+=f",fade=t=in:s=0:n={n}" if entering else f",fade=t=out:s={count-n}:n={n}"
            continue
        ii+=1
        pre=min(first,math.ceil(fps*.25))
        inputs.extend(["-ss",f"{(first-pre)/fps:.9f}","-t",f"{(pre+n)/fps+.09:.9f}",
                       "-threads","3",*FF_LOCAL,"-i",plan["sources"][ref]["path"]])
        v+=(f"[main{ii}];[{ii}:V:0]fps=fps={fps}:start_time=0:round=near,"
            f"trim=start_frame={pre}:end_frame={pre+n},setpts=PTS-STARTPTS,{fit},format=yuva420p")
        if entering:
            v+=f",tpad=start_mode=clone:start={n},fade=t=out:s=0:n={n*2}:alpha=1,trim=start_frame={n},setpts=PTS-STARTPTS"
        else:
            v+=f",fade=t=in:s=0:n={n*2}:alpha=1,setpts=PTS-STARTPTS+{count-n}"
        v+=(f"[over{ii}];[main{ii}][over{ii}]overlay=eof_action=pass:repeatlast=0:format=yuv420")
        if kind=="blur":
            for proportion,sigma in [(1,1.1),(.72,2.6),(.45,5.2),(.22,8)]:
                length=max(1,round(n*proportion))
                start,stop=(0,length-1) if entering else (count-length,count-1)
                v+=f",gblur=sigma={sigma}:steps=2:enable='between(n,{start},{stop})'"
    return v


def overlap(a,b):
    if len(a)!=len(b):
        raise ValueError("原声过渡长度不符")
    left,right=array("h"),array("h")
    left.frombytes(a)
    right.frombytes(b)
    if sys.byteorder!="little":
        left.byteswap()
        right.byteswap()
    for i,y in enumerate(right):
        left[i]=max(-32768,min(32767,left[i]+y))
    if sys.byteorder!="little":
        left.byteswap()
    return left.tobytes()


def append_sound(f, wav, s):
    with wave.open(str(wav),"rb") as src:
        frames=s["fade_in"]
        if frames:
            f.seek(-4*frames,1)
            both=overlap(f.read(4*frames),src.readframes(frames))
            f.seek(-4*frames,1)
            f.write(both)
        while data:=src.readframes(65536):
            f.write(data)
