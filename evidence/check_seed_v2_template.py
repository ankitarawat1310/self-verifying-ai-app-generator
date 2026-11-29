import json
from pathlib import Path
import requests
from transformers import AutoTokenizer
root=Path(__file__).resolve().parents[1]
tok=AutoTokenizer.from_pretrained(root/'exports/svaga-repair-seed-v2/merged',local_files_only=True)
messages=[{'role':'system','content':'You repair Python code.'},{'role':'user','content':'Fix the function.'}]
expected=len(tok.apply_chat_template(messages,tokenize=True,add_generation_prompt=True))
r=requests.post('http://127.0.0.1:11434/api/chat',json={'model':'svaga-repair-seed-v2','messages':messages,'stream':False,'options':{'temperature':0,'num_predict':1,'num_ctx':8192,'num_gpu':0}},timeout=900)
r.raise_for_status(); data=r.json()
result={'model':data['model'],'hf_prompt_tokens':expected,'ollama_prompt_tokens':data.get('prompt_eval_count'),'template_matches':expected==data.get('prompt_eval_count')}
(root/'evidence/seed-v2-template-check.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
print(json.dumps(result),flush=True)
assert result['template_matches'], 'Served prompt token count differs from the training template'