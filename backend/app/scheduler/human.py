"""Estimated handling phases around unchanged recipe processing time."""
import re
from ..schemas import HumanSegment


def detail_task(task, *, enabled=False, mid=False, load=1, unload=1):
    if not enabled:
        return task
    process=task.duration
    task.process_duration=process
    if task.needs_human:
        task.human_segments=[HumanSegment(offset=0,duration=process,label='全程操作',estimated=False)]
        task.human_minutes=process
        return task
    if task.kind not in ('device','preheat','wait'):
        return task
    if task.kind=='preheat':
        load,unload=1,0
    if task.kind=='wait':
        load,unload=min(task.human_minutes,process),0
        # Marinating setup is already part of the original wait interval.
        task.human_segments=[HumanSegment(offset=0,duration=load,label='备料操作')] if load else []
        task.human_minutes=load
        return task
    segments=[]
    if load:
        segments.append(HumanSegment(offset=0,duration=load,label='放入或启动'))
    if mid:
        segments.append(HumanSegment(offset=load+process//2,duration=1,label='中途照看（位置估计）'))
    if unload:
        segments.append(HumanSegment(offset=load+process,duration=unload,label='取出收尾'))
    task.duration=load+process+unload
    task.human_segments=segments
    task.human_minutes=sum(s.duration for s in segments)
    return task


def task_spans(task):
    if task.human_segments:
        return [(s.offset,s.duration) for s in task.human_segments]
    if task.needs_human:
        return [(0,task.duration)]
    return [(0,task.human_minutes)] if task.human_minutes else []


def check_graph(tasks):
    by_id={t.id:t for t in tasks}
    if len(by_id)!=len(tasks):
        raise RuntimeError('任务标识重复，无法可靠排程')
    children={key:[] for key in by_id};degree={key:0 for key in by_id}
    for t in tasks:
        for dep in set(t.deps):
            if dep not in by_id:
                raise RuntimeError(f'步骤依赖不存在: {t.id} -> {dep}')
            degree[t.id]+=1;children[dep].append(t.id)
    queue=[key for key,n in degree.items() if not n];visited=0
    while queue:
        key=queue.pop();visited+=1
        for child in children[key]:
            degree[child]-=1
            if not degree[child]:queue.append(child)
    if visited!=len(tasks):
        raise RuntimeError('步骤依赖存在循环，请核对菜谱')
