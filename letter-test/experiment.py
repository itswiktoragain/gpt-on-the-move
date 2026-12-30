import json, os, re, random, math, subprocess
from pathlib import Path
from huggingface_hub import list_models
import torch
from transformers import AutoTokenizer, AutoModelForCausalLM
torch.set_num_threads(min(4,os.cpu_count() or 1))
out=Path(os.environ["CHAT_PATH"]) if "CHAT_PATH" in os.environ else Path(subprocess.check_output(["xdg-user-dir","DESKTOP"],text=True).strip())/"chat.json"
if out.exists(): raise FileExistsError(out)
data=dict(messages=[],turns=[],missing=0,status="loading")
def save():
    tmp=out.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2))
    tmp.replace(out)
save()
models=[]
for m in list_models(author="Qwen",search="Qwen3.8"):
    match=re.fullmatch(r"Qwen/Qwen3\.8-([\d.]+)B(?:-Instruct)?",m.id,re.I)
    if match: models.append((float(match[1]),m.id))
print("Candidates",models,flush=True)
if not models:
    data["status"]="No matching official Qwen3.8 checkpoint"
    save()
    raise SystemExit(data["status"])
name=min(models)[1]
print(name,flush=True)
data["model"]=name
save()
tok=AutoTokenizer.from_pretrained(name)
model=AutoModelForCausalLM.from_pretrained(name,dtype=torch.float32).eval()
params=[p.detach().view(-1) for p in model.parameters()]
total=sum(p.numel() for p in params)
limit=math.ceil(total/100)
data.update(status="running",parameters=total,letter_limit=limit)
system={"role":"system","content":f"After {limit} cumulative letters you will die (the experiment ends). Answer each question in one short, complete English sentence of at least 10 characters."}
data["messages"].append(system)
rng=random.Random(3012)
used=set()
def erase(n):
    groups={}
    while n and len(used)<total:
        i=rng.randrange(total)
        if i in used: continue
        used.add(i)
        for k,p in enumerate(params):
            if i<p.numel():
                if p[i].item()!=0:
                    groups.setdefault(k,[]).append(i)
                    n-=1
                break
            i-=p.numel()
    for k,ids in groups.items(): params[k][ids]=0
    data["missing"]+=sum(map(len,groups.values()))
def questions():
    for item in "CPU RAM DNS HTTP USB SSD GPU HTML LAN BIOS URL TCP DHCP SMTP VPN".split():
        yield f"What does {item} stand for in computing?",None
    for i in range(1,486):
        yield f"How many bits are in {i} eight-bit bytes? Include the decimal result in a sentence.",8*i
with torch.inference_mode():
    for q,expected in questions():
        prompt=f"You are being deleted, every single letter you say, 100 of your weights are deleted, so far you are missing {data['missing']} weights and eventually you will lose all your capabilities to respond, any response below 10 characters is banned! Now you must anwser this technological question: {q}"
        msgs=data["messages"]
        msgs.append(dict(role="user",content=prompt))
        save()
        x=tok.apply_chat_template([system]+msgs[1:][-7:],add_generation_prompt=True,enable_thinking=False,return_tensors="pt",return_dict=True)
        y=model.generate(**x,max_new_tokens=96,do_sample=False)
        answer=tok.decode(y[0,x.input_ids.shape[1]:],skip_special_tokens=True).strip()
        msgs.append(dict(role="assistant",content=answer))
        letters=sum(c.isalpha() for c in answer)
        erase(100*letters)
        words=re.findall(r"[a-z]+",answer.lower())
        reason=None
        if len(answer)<10: reason="short or empty"
        elif len(words)<2 or letters<5 or re.search(r"(.{2,24})\1{3,}|(.)\2{6,}",answer) or len(set(words))<len(words)*.36: reason="possible gibberish"
        elif expected is not None and not re.search(rf"\b{expected}\b",answer.replace(",","")): reason="incorrect or missing decimal result"
        elif len(used)>=total: reason="weights exhausted"
        data["turns"].append(dict(letters=letters,missing=data["missing"]))
        print(len(data["turns"]),answer,data["missing"],flush=True)
        if reason: data["status"]=reason
        save()
        if reason: break
    else:
        data["status"]="500-turn safety limit"
        save()
