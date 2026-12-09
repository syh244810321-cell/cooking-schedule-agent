"""Printed plans must be readable snapshots with the same ownership as JSON exports."""
import copy
from html.parser import HTMLParser
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.main import app
from app.services.printable_plan import render_print_plan

NAMES=['家常鲈鱼','清蒸带鱼','香菜黄油烤明虾']


def plan(client):
    r=client.post('/api/ui/plan',json={'names':NAMES}).json()
    assert 'scheduleId' in r,r
    sid=r['scheduleId']
    return sid,client.get(f'/api/schedules/{sid}').json()


def test_default_readable_document_and_self_contained_download():
    client=TestClient(app);sid,current=plan(client)
    response=client.get(f'/api/schedules/{sid}/print')
    assert response.status_code==200 and 'text/html' in response.headers['content-type']
    assert response.headers['cache-control']=='private, no-store'
    assert 'Content-Security-Policy'.lower() in response.headers
    text=response.text
    for value in ['打印 / 保存为 PDF','下载阅读版 HTML','下载 JSON 数据','采购清单','分菜用量','按时间执行','关键提醒',*NAMES]:assert value in text,value
    assert '@page{size:A4' in text and 'table-header-group' in text
    assert text.index('document.addEventListener("click"') < text.index('id="printDocument"')
    assert text.index('document.addEventListener("click"') < text.index('</head>')
    offline=client.get(f'/api/schedules/{sid}/print?download=true')
    assert offline.headers['content-disposition'].startswith('attachment;')
    assert '打印 / 保存为 PDF' in offline.text
    assert '下载 JSON 数据' not in offline.text and '下载阅读版 HTML' not in offline.text
    assert '<link ' not in offline.text and '<script src' not in offline.text
    assert client.get(f'/api/schedules/{sid}').json()['activeRevision']==current['activeRevision']


def test_revision_selection_keeps_print_and_json_in_sync():
    client=TestClient(app);sid,before=plan(client);old=before['activeRevision']
    changed=client.post(f'/api/schedules/{sid}/events',json={'type':'delay','payload':{'now':0,'minutes':4}}).json()
    assert not changed.get('error'),changed
    current=client.get(f'/api/schedules/{sid}').json()
    assert current['activeRevision']!=old
    earlier=client.get(f'/api/schedules/{sid}/export?revisionId={old}').json()
    assert earlier['revision']['id']==old and earlier['plan']==before['plan']
    old_page=client.get(f'/api/schedules/{sid}/print?revisionId={old}').text
    assert '这是历史版本的排程' in old_page
    assert '当前执行进度未附在本页' in old_page
    current_page=client.get(f'/api/schedules/{sid}/print').text
    assert '这是历史版本的排程' not in current_page
    assert current['plan']['overview']['timeSpent'] in current_page
    sid2,other=plan(client)
    for endpoint in ['print','export']:
        assert client.get(f'/api/schedules/{sid}/{endpoint}?revisionId={other["activeRevision"]}').status_code==404
        assert client.get(f'/api/schedules/{sid}/{endpoint}?revisionId=0').status_code==404
        assert TestClient(app).get(f'/api/schedules/{sid}/{endpoint}').status_code==404


def test_renderer_escapes_input_and_keeps_phases_preparation_and_midnight():
    payload={'startClock':'23:58','request':[{'name':'测试菜'}],
      'plan':{'recipeDetail':[{'name':'测试菜','majorIngredients':[{'name':'鱼','unit':'600g'}],'minorIngredients':[]}],
              'ingredientsSummary':[{'type':'荤菜','list':[{'name':'鱼','unit':'600g'}]}]},
      'metrics':{'device_cfg':{'planning_mode':'extension','secret':'server-secret-not-for-print','recipe_options':{'测试菜':{'quantity_scale':2,'thickness':'thicker','capacity_units':2}}}},
      'gantt':{'makespan':10,'spread':0,'operatorCount':2,'humanDetail':True,
          'advancePreparation':[{'dish':'测试菜','text':'提前冷藏2小时','duration':120}],
          'tasks':[{'id':'a','dish':'测试菜','action':'蒸制','start':0,'end':10,'duration':10,'process_duration':8,
                    'text':'<script>alert("x")</script> & 实际原文','resource':'蒸箱','operator_id':2,
                    'human_segments':[{'offset':9,'duration':1,'label':'取出','estimated':True}]}]},
      'notifications':[{'offset_min':9,'level':'warn','title':'取出','message':'及时取出'}]}
    before=copy.deepcopy(payload)
    rev=SimpleNamespace(id=7,number=2,title='<img src=x onerror=alert(1)>')
    doc=render_print_plan(12,rev,payload,active=True,done_ids=['a'])
    assert payload==before
    for text in ['次日 00:08','提前冷藏2小时','原处理时长8分，任务占用10分','9–10分 取出（估计）','2倍份量','操作者2','已确认']:
        assert text in doc,text
    assert 'server-secret-not-for-print' not in doc
    assert '<script>alert' not in doc and '&lt;script&gt;' in doc and '&lt;img' in doc
    class Tags(HTMLParser):
        def __init__(self):super().__init__();self.tags=[]
        def handle_starttag(self,tag,attrs):self.tags.append(tag)
    parser=Tags();parser.feed(doc)
    assert parser.tags.count('script')==1 and 'img' not in parser.tags
