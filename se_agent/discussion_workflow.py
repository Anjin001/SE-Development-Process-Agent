"""Persisted multi-group Planning Poker rounds and the human handoff."""
from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from copy import deepcopy
from time import time
from uuid import uuid4

from .agent_client import AgentError
from .contracts import InvalidReference, InvalidState, VersionConflict
from .limits import MODEL_TIMEOUT_SECONDS
from .issue_grounding import eligible
from .planning_poker import (CARDS, MAX_OPTIONS, TOPICS_PER_CALL, checked_ballot, checked_recommendations,
                             compare, make_topics, offline_ballot, specification_update)
from .synthesis import _cancellation_suggestion

MAX_ROUNDS = 5
MAX_NOTES = 60


def _new():
    return dict(step="preparing", revision=0, topics=[], rounds=[], notes=[], active=None,
                materials={}, latest=None, version_marks=[], evaluations=[], mode=None)


def _proposal(spec):
    return {key: deepcopy(spec[key]) for key in ("id", "version", "decisions", "open_items")}


def _text(value, name, limit=1500):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise InvalidReference(f"请填写{name}（最多 {limit} 字）。")
    return value.strip()


def _grounded_discussion(job, data):
    # Explicit simulation keeps its original demo/discussion behavior even
    # if a test or caller supplies a compatible synthetic agent function.
    return data.get("mode")=="model" and job.get("settings",{}).get("mode")!="mock"


class DiscussionWorkflow:
    def __init__(self, pipeline):
        self.pipeline = pipeline
        self.db = pipeline.db
        self.reviews = pipeline.workspace.reviews

    def view(self, job):
        if job["settings"].get("discussion_mode") != "poker":
            return None
        data = job.get("discussion") or _new()
        view = {k: data[k] for k in ("step", "revision", "topics", "rounds", "notes",
                                    "materials", "latest", "evaluations", "mode")}
        view["version_marks"] = data.get("version_marks", [])
        if data["step"] == "handoff" and data["latest"] and job["project_id"]:
            first = data["latest"]["version"]
            versions = self.reviews.get(job["project_id"])["versions"]
            additions = [spec for i, spec in enumerate(versions) if spec["version"] > first
                         and (spec["status"] == "confirmed" or i == len(versions) - 1)]
            if additions:
                view["latest"] = _proposal(additions[-1])
                view["version_marks"] = [*view["version_marks"], *[
                    dict(version=spec["version"], label="修订后的方案", revised=True, status=spec["status"])
                    for spec in additions]]
        view["branches"] = data.get("branches", [])
        view["parent"] = data.get("parent")
        # Drafts can be inspected by the human operator, while each group still gets
        # only its own brief and draft when it is working on its proposal.
        view["drafts"] = list(job["drafts"].values())
        active = data["active"]
        if active:
            view["active"] = dict(number=active["number"], topics=active["topics"],
                                  submitted=sorted(group["id"] for group in job["groups"]
                                                   if len(active["ballots"].get(group["id"], {})) == len(active["topics"])))
            if data["step"] == "discuss":
                view["active"]["results"] = active["results"]
                view["active"]["answers"] = active.get("answers", {})
                view["active"]["deliberations"] = active.get("deliberations", {})
        return view

    def room(self, job):
        data = job.get("discussion") or {}
        pid = job.get("project_id")
        review = self.reviews.get(pid) if pid else None
        versions = review["versions"] if review else []
        tags = {item["version"]:item for item in data.get("version_marks", [])}
        sources = review["version_sources"] if review else {}
        in_race = job["stage"] in ("goal", "groups", "race")
        evaluations = (review.get("evaluation_checkpoint", review["evaluations"])
                       if review and not in_race else [])
        return dict(drafts=list(job["drafts"].values()), evaluations=evaluations,
                    materials=data.get("materials", {}), branches=data.get("branches", []),
                    parent=data.get("parent"), turns=data.get("group_turns", []),
                    revision=data.get("revision", 0), versions=[
                        dict(id=spec["id"], version=spec["version"], status=spec["status"],
                             round=spec["round"], label=tags.get(spec["version"], {}).get("label"),
                             group_count=len(sources.get(spec["version"], {}).get("drafts", [])))
                        for spec in versions])

    def group_chat(self, key, payload):
        text = _text(payload.get("text"), "消息")
        group_id = payload.get("group_id")
        message_id = uuid4().hex
        with self.db.tx():
            job = self.pipeline._read(key)
            group = next((item for item in job["groups"] if item["id"] == group_id), None)
            if not group:
                raise InvalidReference("找不到指定小组。")
            data = job.get("discussion") or _new()
            turns = data.setdefault("group_turns", [])
            free = job.get("execution_policy")=="outcome-v1"
            if free:
                from .outcome.protocol import redact
                if (job["status"] in ("completed","cancelled") or job["stage"] in ("plan","start","develop","delivery")
                        or payload.get("phase",job["phase"])!=job["phase"]):
                    raise InvalidState("本轮讨论已交接，请到当前运行提问。")
                text = redact(text)
                message_id = payload.get("request_id") or message_id
                if not isinstance(message_id,str) or len(message_id)>160:
                    raise InvalidReference("无效的消息编号。")
                previous = next((item for item in turns if item["id"]==message_id),None)
                if previous:
                    if previous["group_id"]!=group_id or previous["text"]!=text:
                        raise InvalidState("这条消息已发送给其他小组。")
                    return self.pipeline.public(key)
            elif len(turns) >= MAX_NOTES:
                raise InvalidState("本轮对话已达到记录上限。")
            turns.append(dict(id=message_id, group_id=group_id, text=text, time=time(), state="pending"))
            if not free and job["settings"].get("discussion_mode") == "poker" and len(data["notes"]) < MAX_NOTES:
                data["notes"].append(dict(text=text, topic_id=None, group_id=group_id, time=time(),
                                          from_round=len(data["rounds"]) + (2 if data["active"] else 1)))
            data["revision"] += 1
            job["discussion"] = data
            self.pipeline._save(job)
            phase = job["phase"]
            context = dict(group_id=group_id, focus=group["focus"], message=text,
                           requirement=job["markdown"][:6000], stage=job["stage"],
                           materials=deepcopy(data["materials"].get(group_id, {})),
                           draft=deepcopy(job["drafts"].get(group_id)),
                           conversation=[deepcopy(item) for item in turns if item["group_id"] == group_id][-8:])
        agent = self.pipeline.agent() if job["settings"].get("mode") != "mock" else None
        try:
            failure = None
            if free and agent:
                from .codebuddy_runtime import cli_node
                from .outcome.dialog import stage_context,invoke
                from .outcome.protocol import dump
                scope = ("workflow",key,"discussion:"+group_id+":questions")
                prompt = "你是当前讨论小组。请依据本组材料直接答复用户的问题，不修改方案、文件或进度。\n"+dump(redact(context))
                with stage_context(self.pipeline, job, interaction=True), cli_node(*scope):
                    answer = redact(invoke(agent,prompt,mode="ask"))
            else:
                result = agent("discussion_group_chat", context) if agent else None
                answer = result.get("answer") if isinstance(result, dict) else None
        except (AgentError, ValueError, OSError) as exc:
            if not free and not isinstance(exc,AgentError):
                raise
            failure = redact(str(exc)) if free else None
            answer = None
        with self.db.tx():
            job = self.pipeline._read(key)
            data = job.get("discussion") or {}
            turn = next((item for item in data.get("group_turns", []) if item["id"] == message_id), None)
            if job["phase"] == phase and turn:
                if isinstance(answer, str) and answer.strip():
                    turn.update(state="answered", answer=answer.strip() if free else answer.strip()[:4000])
                else:
                    turn.update(state="saved", answer=failure or "消息已记录。小组模型暂未回复。")
                data["revision"] += 1
                self.pipeline._save(job)
        return self.pipeline.public(key)

    def material(self, key, group, kind, value, reset=False):
        with self.db.tx():
            job = self.pipeline._read(key)
            data = job.get("discussion") or _new()
            job["discussion"] = data
            if reset:
                data["materials"][group] = dict(ideas=[], challenge=None)
            else:
                artifact = data["materials"].setdefault(group, dict(ideas=[], challenge=None))
                if kind == "idea":
                    artifact["ideas"].append(value)
                else:
                    artifact["challenge"] = value
            self.pipeline._save(job)

    def initialize(self, key, review, agent):
        with self.db.tx():
            job = self.pipeline._read(key)
            data = job.get("discussion") or _new()
            job["discussion"] = data
            data.update(step="agenda", topics=make_topics(review["specification"], review["drafts"], review["requirement"],grounded=bool(agent and job["settings"].get("mode")!="mock")),
                        latest=_proposal(review["specification"]), evaluations=review["evaluations"],
                        version_marks=[dict(version=review["latest_version"], label="综合草稿")],
                        mode="model" if agent else "mock", revision=data["revision"] + 1)
            job.update(stage="discussion", discussion=data)
            if not job["groups"]:
                job["groups"] = [dict(id=draft["id"], focus=draft["title"], prompt="") for draft in review["drafts"]]
                job["drafts"] = {draft["id"]: draft for draft in review["drafts"]}
            self.pipeline._save(job)
        self.pipeline._event(key, "已整理讨论议题，发布整合草稿")

    def run(self, job, agent):
        key = job["id"]
        data = job["discussion"]
        if data["step"] in ("agenda", "checkpoint"):
            with self.pipeline.review_lock, self.db.tx():
                latest = self.pipeline._read(key)
                if latest["status"] == "running":
                    self._next(latest)
                    latest["discussion"]["revision"] += 1
                    self.pipeline._save(latest)
            return
        if data["mode"] == "model" and agent is None:
            raise InvalidState("已保留讨论检查点。请配置模型 API 后继续实测。")
        agent = agent if data["mode"] == "model" else None
        if data["step"] == "vote":
            self._vote(job, agent)
        elif data["step"] == "discuss":
            self._finish(job, agent)

    def _next(self, job, explicit=False):
        data, settings = job["discussion"], job["settings"]
        pending = [t for t in data["topics"] if t["resolved"] is None]
        exhausted = pending and len(data["rounds"]) >= settings["discussion_rounds"]
        if exhausted and data["mode"] == "model" and not settings["discussion_pause"]:
            # Only settle when the groups actually backed a permissible option.
            # Keep ties and explicitly protected decisions available for review.
            choices = {}
            results = {row["id"]:row for row in data["rounds"][-1]["results"]}
            for topic in pending:
                row = results.get(topic["id"])
                if not row:
                    continue
                votes = row["votes"]
                ranked = sorted(((sum(v["option_id"] == opt["id"] for v in votes), opt)
                                 for opt in topic["options"]), key=lambda pair:pair[0], reverse=True)
                if (ranked and ranked[0][0] > len(votes)/2
                        and eligible(ranked[0][1],topic["id"],_grounded_discussion(job,data))):
                    count, option = ranked[0]
                    choices[topic["id"]] = dict(**option, reason=f"讨论轮数已到，主理人采用 {count}/{len(votes)} 组支持的做法；工作量估算保留各组原牌。")
            if choices:
                spec = self._save_spec(job, choices, "主理人按末轮多数意见定案")
                data.setdefault("version_marks", []).append(dict(version=spec["version"], label="主理人采纳多数意见"))
                for topic in pending:
                    if topic["id"] in choices:
                        topic["resolved"] = choices[topic["id"]]
                pending = [t for t in pending if not t["resolved"]]
                exhausted = bool(pending)
        if exhausted and not settings["discussion_pause"] and (_grounded_discussion(job,data) or all(
                t["options"] and not any(o.get("needs_human") for o in t["options"]) for t in pending)):
            # Keep the original ballots available to the decisions stage.
            self._current_spec(job)
            data["step"] = "handoff"
            job.update(status="running", stage="decisions", gate=None, error=None,
                       activity="讨论轮数已到，主理人正在处理剩余分歧")
            return
        if exhausted and explicit:
            raise InvalidState("还有议题未收敛。请给出人工决定，或提高轮数上限后继续。")
        if exhausted or (settings["discussion_pause"] and not explicit):
            job.update(status="gate", gate="discussion", timeout=0,
                       activity="还有未收敛议题，等待人工处理" if exhausted else "讨论结果已同步，等待你的下一步")
        elif pending:
            self._current_spec(job)
            data["active"] = dict(number=len(data["rounds"]) + 1, topics=deepcopy(pending),
                                  based_on=data["latest"]["version"], notes=deepcopy(data["notes"]), ballots={},
                                  deliberations={})
            data["step"] = "vote"
            job.update(status="running", gate=None, error=None, activity="开始收集各组的独立牌面")
        else:
            self._current_spec(job)
            data["step"] = "handoff"
            job.update(status="running", stage="decisions", gate=None, error=None, activity="讨论方案已交接")

    def _vote(self, job, agent):
        key, data = job["id"], job["discussion"]
        active = data["active"]
        with self.pipeline.review_lock:
            review = self.reviews.snapshot(self.reviews.get(job["project_id"]))
        drafts = {draft["id"]: draft for draft in review["drafts"]}
        groups = job["groups"]
        if len(groups) < 2:
            raise InvalidState("小组讨论至少需要两个已有草案。")
        last = data["rounds"][-1]["results"] if data["rounds"] else []
        items = {row["id"]: row["text"] for row in review["requirement"]["items"]}
        self.pipeline._event(key, f"第 {active['number']} 轮：各组独立选做法并估算", timeout=MODEL_TIMEOUT_SECONDS if agent else 0)

        def cast(group):
            id_ = group["id"]
            remaining = [topic for topic in active["topics"] if topic["id"] not in active["ballots"].get(id_, {})]
            for offset in range(0, len(remaining), TOPICS_PER_CALL):
                if self.pipeline._current_status(key) != "running":
                    return
                topics = remaining[offset:offset + TOPICS_PER_CALL]
                ids = {t["id"] for t in topics}
                refs = {ref for t in topics for ref in t["refs"]}
                prior = [dict(id=row["id"], votes=row["votes"], finding=row["finding"],
                              options=row["options"], discussion=row.get("discussion"))
                         for row in last if row["id"] in ids]
                context = dict(group=dict(id=id_, focus=group["focus"], prompt=group["prompt"]),
                               groups=[g["id"] for g in groups], round=active["number"], topics=topics, allowed_points=list(CARDS),
                               requirements={ref: items[ref] for ref in sorted(refs)},
                               own_claims=[claim for claim in drafts[id_]["claims"]
                                           if refs.intersection(claim["requirement_ids"])],
                               previous_reveal=prior, previous_answers={k:v for k,v in (data["rounds"][-1].get("answers", {}) if last else {}).items() if k.split("/")[0] in ids}, suggestions=[note for note in active["notes"]
                                   if (not note.get("group_id") or note["group_id"] == id_)
                                   and (not note["topic_id"] or note["topic_id"] in ids)])
                recorded = active.get("deliberations", {}).get(id_, {})
                if active["number"] > 1 or context["suggestions"]:
                    missing = [topic for topic in topics if topic["id"] not in recorded]
                    if missing:
                        other_claims = {group_id: [claim for claim in draft["claims"]
                            if refs.intersection(claim["requirement_ids"])]
                            for group_id, draft in drafts.items() if group_id != id_}
                        if agent:
                            report = agent("discussion_deliberate", deepcopy(dict(context, topics=missing,
                                                                                  other_claims=other_claims)))
                            reviews = report.get("reviews") if isinstance(report, dict) else None
                            if not isinstance(reviews, list):
                                raise AgentError("小组没有返回可公开的讨论结果。")
                            allowed = {t["id"]:{o["id"] for o in t["options"]} for t in missing}
                            for row in reviews:
                                if (not isinstance(row, dict) or not isinstance(row.get("topic_id"), str)
                                        or row["topic_id"] not in allowed):
                                    raise AgentError("小组讨论结果引用了无效议题。")
                                topic_id = row["topic_id"]
                                sources = row.get("source_option_ids")
                                if (not isinstance(sources, list) or
                                        any(not isinstance(s, str) or s not in allowed[topic_id] for s in sources)):
                                    raise AgentError("小组讨论结果引用了无效做法。")
                                recorded[topic_id] = dict(summary=_text(row.get("summary"), "组内取舍", 850),
                                                          source_option_ids=sources)
                            if not allowed.keys() <= recorded.keys():
                                raise AgentError("小组讨论结果缺少议题。")
                        else:
                            for topic in missing:
                                other = [o for o in topic["options"] if any(g != id_ for g in o["groups"])]
                                recorded[topic["id"]] = dict(
                                    summary="离线示例：对照其他组的做法和已收到的反馈，再选择本组选项。",
                                    source_option_ids=[o["id"] for o in other])
                        with self.db.tx():
                            current = self.pipeline._read(key)
                            current["discussion"]["active"].setdefault("deliberations", {})[id_] = deepcopy(recorded)
                            self.pipeline._save(current)
                    context["deliberation"] = {topic["id"]:recorded[topic["id"]] for topic in topics}
                for _ in range(2):
                    raw = (agent("discussion_vote", deepcopy(context)) if agent
                           else offline_ballot(topics, id_, active["number"]))
                    try:
                        votes = checked_ballot(raw, topics)
                        for row in raw["votes"]:
                            ask = row.get("ask")
                            if ask is None:
                                continue
                            if (not isinstance(ask, dict) or ask.get("to") == id_
                                    or ask.get("to") not in context["groups"]
                                    or not isinstance(ask.get("text"), str) or not ask["text"].strip()):
                                raise ValueError("追问需要指向另一个已有小组，并说明具体问题")
                            votes[row["topic_id"]]["ask"] = dict(to=ask["to"], text=ask["text"].strip()[:600])
                    except ValueError as exc:
                        context["validation"] = str(exc)
                    else:
                        break
                else:
                    raise AgentError(id_ + " 组没有返回有效牌面：" + context["validation"])
                with self.db.tx():
                    current = self.pipeline._read(key)
                    current["discussion"]["active"]["ballots"].setdefault(id_, {}).update(votes)
                    self.pipeline._save(current)

        failures = []
        with ThreadPoolExecutor(max_workers=min(len(groups), job["settings"]["race_parallel"]),
                                thread_name_prefix="discussion-vote") as pool:
            futures = {pool.submit(copy_context().run, cast, group): group["id"] for group in groups}
            for result in as_completed(futures):
                try:
                    result.result()
                except (AgentError, ValueError) as exc:
                    failures.append((futures[result], str(exc)))
        with self.db.tx():
            current = self.pipeline._read(key)
            if current["status"] != "running":
                return
            if failures:
                raise AgentError("独立出牌未完成，已保留其他组的牌面。"
                                 + "；".join(f"{group} 组：{error}" for group, error in sorted(failures)))
            current_data = current["discussion"]
            active = current_data["active"]
            active["results"] = compare(active["topics"], active["ballots"])
            current_data.update(step="discuss", revision=current_data["revision"] + 1)
            self.pipeline._save(current)
        self.pipeline._event(key, f"第 {active['number']} 轮：全组牌面已同时公开")

    def _finish(self, job, agent):
        key = job["id"]
        active = job["discussion"]["active"]
        unresolved = [row for row in active["results"] if not row["agreed"]]
        # Questions travel only after all groups reveal. Persist each batch so a
        # paused or interrupted exchange resumes without asking it twice.
        for group in job["groups"]:
            recipient = group["id"]
            questions = []
            for row in active["results"]:
                for vote in row["votes"]:
                    ask = vote.get("ask")
                    if ask and ask["to"] == recipient:
                        qid = row["id"] + "/" + vote["group_id"]
                        if qid not in active.get("answers", {}):
                            questions.append(dict(id=qid, question=ask["text"], sender=vote["group_id"],
                                                  topic=row["question"], options=row["options"], votes=row["votes"]))
            for offset in range(0, len(questions), TOPICS_PER_CALL):
                if self.pipeline._current_status(key) != "running":
                    return
                batch = questions[offset:offset + TOPICS_PER_CALL]
                self.pipeline._event(key, recipient + " 组正在回应已公开的追问")
                reply = agent("discussion_reply", dict(group=group, questions=batch)) if agent else {}
                rows = reply.get("answers") if isinstance(reply, dict) else None
                if not isinstance(rows, list):
                    raise AgentError(recipient + " 组没有返回追问答复。")
                answers = {r["id"]:r["text"].strip() for r in rows
                           if isinstance(r, dict) and isinstance(r.get("id"), str) and isinstance(r.get("text"), str) and r["text"].strip()}
                if set(answers) != {q["id"] for q in batch} or len(rows) != len(batch):
                    raise AgentError(recipient + " 组返回的答复与追问不对应。")
                with self.db.tx():
                    saved = self.pipeline._read(key)
                    saved["discussion"]["active"].setdefault("answers", {}).update(answers)
                    self.pipeline._save(saved)
                active.setdefault("answers", {}).update(answers)
        recommendations = {}
        if agent and unresolved:
            with self.pipeline.review_lock:
                requirement = self._current_spec(job)["requirement"]
            items = {row["id"]:row["text"] for row in requirement["items"]}
            self.pipeline._event(key, "主理人归纳摊牌分歧并提出下一轮选项", timeout=MODEL_TIMEOUT_SECONDS)
            for offset in range(0, len(unresolved), TOPICS_PER_CALL):
                if self.pipeline._current_status(key) != "running":
                    return
                batch = unresolved[offset:offset + TOPICS_PER_CALL]
                refs = {ref for row in batch for ref in row["refs"]}
                ids = {row["id"] for row in batch}
                try:
                    raw = agent("discussion_moderate", dict(round=active["number"], results=batch,
                        answers=active.get("answers", {}), requirements={ref:items[ref] for ref in sorted(refs)},
                        deliberations={group:{k:v for k,v in rows.items() if k in ids}
                                       for group, rows in active.get("deliberations", {}).items()},
                        suggestions=[note for note in active["notes"] if not note.get("group_id")
                                     and (not note["topic_id"] or note["topic_id"] in ids)]))
                    recommendations.update(checked_recommendations(raw, batch))
                except (AgentError, ValueError):
                    self.pipeline._event(key, "主理人小结暂不可用，本轮保留各组原始分歧")
        with self.pipeline.review_lock, self.db.tx():
            current = self.pipeline._read(key)
            if current["status"] != "running":
                return
            data = current["discussion"]
            requirement = self._current_spec(current)["requirement"]
            choices, results = {}, deepcopy(active["results"])
            current_topics = {topic["id"]: topic for topic in data["topics"]}
            for row in results:
                id_ = row["id"]
                if row["agreed"]:
                    option = next(o for o in row["options"] if o["id"] == row["selected"])
                    if not eligible(option,id_,_grounded_discussion(current,data)):
                        # An old checkpoint or a new moderator suggestion can
                        # still contain options without a same-issue source.
                        row.update(agreed=False, selected=None, finding="没有这条问题的具体依据，不能作为规则。")
                        continue
                    choices[id_] = dict(**option, reason=f"第 {active['number']} 轮 · {row['finding']} "
                                        + "；".join(f"{v['group_id']} 组：{v['reason']}" for v in row["votes"])[:700])
                    current_topics[id_]["resolved"] = choices[id_]
                elif id_ in recommendations:
                    rec = recommendations[id_]
                    row["discussion"] = rec["summary"]
                    option = rec["option"]
                    if option and len(current_topics[id_]["options"]) < MAX_OPTIONS and not any(
                            o["text"] == option["text"] for o in current_topics[id_]["options"]):
                        option["id"] = f"M-{active['number']}-{id_}"
                        option["needs_human"] = _cancellation_suggestion(requirement, option)
                        current_topics[id_]["options"].append(option)
                        row["proposed"] = option
            waiting = len(results) - len(choices)
            progress = f"第 {active['number']} 轮：{len(choices)} 项收敛，{waiting} 项待继续讨论。"
            if choices:
                self._save_spec(current, choices, progress)
            version = data["latest"]["version"]
            data["rounds"].append(dict(number=active["number"], based_on=active["based_on"], results=results,
                                       version=version, proposal=data["latest"], notes=active["notes"], answers=active.get("answers", {}),
                                       deliberations=active.get("deliberations", {}),
                                       summary=progress, time=time()))
            data.update(active=None, step="checkpoint", revision=data["revision"] + 1)
            self.pipeline._save(current)
        message = f"{progress} 方案 v{version} 已同步。"
        self.pipeline._event(key, message)
        self.pipeline._message(key, "steward", message)

    def _current_spec(self, job):
        pid, data = job["project_id"], job["discussion"]
        review = self.reviews.snapshot(self.reviews.get(pid))
        if not review["specification"] or review["latest_version"] != data["latest"]["version"]:
            raise VersionConflict("评审页已有变更，请在「轮次与推进方式」中同步评审页的新版本。",
                                  current_version=review["latest_version"])
        return review

    def _save_spec(self, job, changes, note, *, opened=None, actor="steward"):
        review = self._current_spec(job)
        data = job["discussion"]
        payload = specification_update(review, data["topics"], changes, note, opened)
        result = self.reviews.change(job["project_id"], "save", payload, actor=actor)
        spec = result["specification"]
        data["latest"] = _proposal(spec)
        if actor == "human":
            data.setdefault("version_marks", []).append(dict(version=spec["version"], label="人工修改"))
        return spec

    def _branch_changes(self, job, branch_id):
        branch = self.pipeline._read(branch_id)
        data = branch.get("discussion") or {}
        parent = data.get("parent") or {}
        if parent.get("job_id") != job["id"]:
            raise InvalidReference("请选择从当前方案开出的分支。")
        latest = self.reviews.snapshot(self.reviews.get(job["project_id"]))["specification"]
        base = self.reviews.version(job["project_id"], latest["id"], parent["version"])
        tip = self._current_spec(branch)["specification"]
        before = {row["id"]:row for row in base["open_items"]}
        main = {row["id"]:row for row in latest["open_items"]}
        rows = []
        for item in tip["open_items"]:
            id_ = item["id"]
            if id_ not in before or id_ not in main:
                continue
            if before[id_]["affected_requirement_ids"] != item["affected_requirement_ids"]:
                continue
            values = before[id_]["resolution"], main[id_]["resolution"], item["resolution"]
            if values[2] is None or values[2] in values[:2]:
                continue
            rows.append(dict(id=id_,question=item["question"],base=values[0],main=values[1],
                             branch=values[2],conflict=values[0] != values[1]))
        return dict(main_version=latest["version"], branch_version=tip["version"], changes=rows)

    def command(self, key, payload):
        action = payload.get("action")
        if action == "group_chat":
            return self.group_chat(key, payload)
        resume = False
        needs_review = action in ("advance", "settings", "sync_spec", "edit_topic", "add_option", "fork",
                                  "compare_branch", "merge_branch",
                                  "resolve", "reopen", "create_topic")
        with self.pipeline.review_lock if needs_review else nullcontext(), self.db.tx():
            job = self.pipeline._read(key)
            if (action not in ("fork", "compare_branch") and
                    (job["settings"].get("discussion_mode") != "poker"
                     or job["stage"] not in ("groups", "race", "evaluate", "merge", "discussion")
                     or job["status"] in ("completed", "cancelled"))):
                raise InvalidState("当前讨论已交接，请在对应方案版本上继续编辑。")
            data = job.get("discussion") or _new()
            job["discussion"] = data
            if "expected_revision" in payload and payload["expected_revision"] != data["revision"]:
                raise VersionConflict("讨论已更新，建议仍在输入框中。请核对后再提交。",
                                      current_revision=data["revision"])
            id_ = payload.get("topic_id")
            topic = next((row for row in data["topics"] if row["id"] == id_), None)
            if id_ is not None and topic is None:
                raise InvalidReference("找不到指定的讨论议题。")
            if action in ("compare_branch", "merge_branch"):
                branch_id = payload.get("branch_id")
                if not isinstance(branch_id, str):
                    raise InvalidReference("请选择需要比较的分支。")
                preview = self._branch_changes(job, branch_id)
                if action == "compare_branch":
                    return preview
                if job["stage"] != "discussion" or job["status"] not in ("gate", "paused", "failed") or data["active"]:
                    raise InvalidState("请在主线两轮之间采纳分支决定。")
                if any(payload.get(name) != preview[name] for name in ("main_version", "branch_version")):
                    raise VersionConflict("方案已经更新，请重新打开对比。")
                selected = payload.get("selected")
                available = {row["id"]:row for row in preview["changes"]}
                if not isinstance(selected, list) or not selected or any(
                        not isinstance(id_, str) or id_ not in available for id_ in selected):
                    raise InvalidReference("请勾选要采纳的议题。")
                topics = {row["id"]:row for row in data["topics"]}
                if any(id_ not in topics for id_ in selected):
                    raise InvalidState("请先在主线打开要采纳的议题。")
                changes = {id_:dict(text=available[id_]["branch"],groups=[],source="human",
                                    human_confirmed=True,reason="人工对比分支后采纳。") for id_ in selected}
                self._save_spec(job, changes, "采纳分支议题 " + "、".join(changes), actor="human")
                for id_, value in changes.items():
                    topics[id_]["resolved"] = value
                data["version_marks"][-1].update(label="采纳分支决定", branch_id=branch_id,
                                                  branch_version=preview["branch_version"],
                                                  adopted=[deepcopy(available[id_]) for id_ in changes])
            elif action == "fork":
                version = payload.get("version")
                pid = job.get("project_id")
                versions = self.reviews.get(pid)["versions"] if pid else []
                base = next((item for item in versions if item["version"] == version), None)
                if type(version) is not int or not base or base["selection"] == "goal":
                    raise InvalidReference("请选择已经保存、带有小组草案的方案版本。")
                direction = _text(payload.get("text"), "分支探索方向", 500)
                child = self.reviews.fork_version(pid, base["id"], version)
                child_key = uuid4().hex
                parent = dict(job_id=key, version=version)
                branch = _new()
                branch.update(parent=parent, step="agenda", latest=_proposal(child["specification"]),
                              topics=make_topics(child["specification"], child["drafts"], child["requirement"],grounded=_grounded_discussion(job,data)),
                              version_marks=[dict(version=1,label="分支起点")],
                              mode=data["mode"] or ("model" if job["settings"].get("mode") != "mock"
                                                    and self.pipeline.agent() else "mock"),
                              evaluations=child["evaluations"],
                              notes=[dict(text=direction,topic_id=None,group_id=None,time=time(),from_round=1)])
                for item in child["specification"]["open_items"]:
                    if item["resolution"] is None:
                        continue
                    open_item = dict(item, resolution=None, decision_id=None)
                    topic = make_topics({"open_items":[open_item],"decisions":[]},child["drafts"],child["requirement"],
                                        grounded=_grounded_discussion(job,data))[0]
                    topic["resolved"] = dict(text=item["resolution"], source="baseline")
                    branch["topics"].append(topic)
                settings = dict(job["settings"], discussion_mode="poker", discussion_pause=True,
                                gates=list(dict.fromkeys([*job["settings"]["gates"], "plan"])))
                self.pipeline._save(dict(id=child_key, title=f"{job['title']} · 从 v{version} 探索",
                    markdown=child["requirement"]["markdown"], phase=1, created=time(), stage="discussion",
                    status="gate", gate="discussion", error=None, activity="分支已建立，选择要重新讨论的议题",
                    activity_at=time(), timeout=0, events=[], messages=[], settings=settings, accepted=[],
                    project_id=child["id"], run_id=None, summary=None, target=None, delivery=None,
                    groups=[dict(id=draft["id"], focus=draft["title"], prompt="") for draft in child["drafts"]],
                    drafts={draft["id"]:draft for draft in child["drafts"]}, resolutions={}, retries={},discussion=branch))
                data.setdefault("branches", []).append(dict(job_id=child_key, version=version, title=direction))
            elif action == "suggest":
                text = _text(payload.get("text"), "建议")
                group_id = payload.get("group_id")
                if group_id is not None and group_id not in [group["id"] for group in job["groups"]]:
                    raise InvalidReference("找不到指定小组。")
                if len(data["notes"]) >= MAX_NOTES:
                    raise InvalidState("本次讨论的建议已达到记录上限。")
                data["notes"].append(dict(text=text, topic_id=id_, group_id=group_id, time=time(),
                                          from_round=len(data["rounds"]) + (2 if data["active"] else 1)))
            elif action == "advance":
                if job["stage"] != "discussion" or job["status"] not in ("gate", "paused", "failed"):
                    raise InvalidState("当前节点还没有可继续的检查点。")
                if data["step"] in ("agenda", "checkpoint"):
                    self._next(job, explicit=True)
                else:
                    job.update(status="running", gate=None, error=None, activity="从讨论检查点继续")
                resume = True
            elif action == "settings":
                rounds, pause = payload.get("rounds"), payload.get("pause")
                if type(rounds) is not int or not 1 <= rounds <= MAX_ROUNDS or type(pause) is not bool:
                    raise InvalidReference(f"讨论轮数需介于 1 和 {MAX_ROUNDS}。")
                if rounds < len(data["rounds"]) + bool(data["active"]):
                    raise InvalidReference("轮数上限不能小于已经开始的轮数。")
                job["settings"].update(discussion_rounds=rounds, discussion_pause=pause)
                if not pause and job["stage"] == "discussion" and job["status"] == "gate":
                    self._next(job)
                    resume = job["status"] == "running"
            elif action == "sync_spec":
                if job["stage"] != "discussion" or job["status"] not in ("gate", "paused", "failed"):
                    raise InvalidState("请先暂停讨论，再同步方案版本。")
                review = self.reviews.snapshot(self.reviews.get(job["project_id"]))
                spec = review["specification"]
                if not spec or spec["version"] == data["latest"]["version"]:
                    raise InvalidState("评审页没有更新的综合方案。")
                if {draft["id"] for draft in review["drafts"]} != {group["id"] for group in job["groups"]}:
                    raise InvalidState("参评小组已变化，请从评审页接管最新方案。")
                data.update(step="checkpoint" if data["rounds"] else "agenda", latest=_proposal(spec),
                            topics=make_topics(spec, review["drafts"], review["requirement"],grounded=_grounded_discussion(job,data)), active=None,
                            evaluations=review["evaluations"])
                job["drafts"] = {draft["id"]:draft for draft in review["drafts"]}
                data.setdefault("version_marks", []).append(dict(version=spec["version"], label="评审页同步"))
                job.update(status="gate", gate="discussion", error=None, timeout=0, activity="已同步评审页的新版本")
            elif action in ("edit_topic", "add_option", "resolve", "reopen", "create_topic"):
                if job["stage"] != "discussion" or job["status"] not in ("gate", "paused", "failed") or data["active"]:
                    raise InvalidState("请在两轮之间编辑议题。当前轮可先记录建议。")
                if action != "create_topic" and topic is None:
                    raise InvalidReference("请先选择需要编辑的议题。")
                if action == "create_topic":
                    spec = data["latest"]
                    protected = {item.get("decision_id") for item in spec["open_items"]}
                    decision = next((row for row in spec["decisions"] if row["id"] == payload.get("decision_id")
                                     and row["id"] not in protected), None)
                    if not decision:
                        raise InvalidReference("请选择一个尚未进入讨论的草案决定。")
                    question = _text(payload.get("text"), "重新讨论的问题", 500)
                    used = {item["id"] for item in spec["open_items"]}
                    index = next(i for i in range(1, len(used) + 2) if f"OPEN-{i:02d}" not in used)
                    issue = dict(id=f"OPEN-{index:02d}", question=question, blocking=True, resolution=None,
                                 affected_requirement_ids=decision["requirement_ids"])
                    requirement = self.reviews.get(job["project_id"])["requirement"]
                    topic = make_topics({"open_items":[issue],"decisions":[]}, list(job["drafts"].values()), requirement,
                                        grounded=_grounded_discussion(job,data))[0]
                    if not any(o["text"] == decision["choice"] for o in topic["options"]):
                        topic["options"] = [dict(id="BASE-"+decision["id"], text=decision["choice"],
                                                 groups=decision["draft_ids"], claim_ids=[], source="baseline",
                                                 needs_human=_cancellation_suggestion(requirement, {"text":decision["choice"]})),
                                            *topic["options"][:MAX_OPTIONS-1]]
                    data["topics"].append(topic)
                    self._save_spec(job, {}, "人工将 " + decision["id"] + " 送回讨论。",
                                    opened=(issue, decision["id"]), actor="human")
                elif action == "edit_topic":
                    topic["question"] = _text(payload.get("text"), "议题", 500)
                    self._save_spec(job, {}, "人工改写了 " + id_ + " 的议题。", actor="human")
                elif action == "add_option":
                    text = _text(payload.get("text"), "候选做法")
                    if len(topic["options"]) >= MAX_OPTIONS or any(o["text"] == text for o in topic["options"]):
                        raise InvalidReference("议题的候选做法已满，或这条做法已存在。")
                    requirement = self.reviews.get(job["project_id"])["requirement"]
                    topic["options"].append(dict(id=f"H-{data['revision']+1}", text=text, groups=[], claim_ids=[],
                                                 source="human", needs_human=_cancellation_suggestion(requirement, {"text":text})))
                elif action == "resolve":
                    option_id = payload.get("option_id")
                    option = next((o for o in topic["options"] if o["id"] == option_id), None)
                    if option_id and not option:
                        raise InvalidReference("请选择该议题下的候选做法。")
                    value = deepcopy(option) if option else dict(id=None, groups=[], claim_ids=[], source="human",
                                                                 text=_text(payload.get("text"), "人工决定"))
                    value.update(source="human", human_confirmed=True, reason=_text(payload.get("reason"), "决定理由", 500))
                    self._save_spec(job, {id_: value}, "人工确定 " + id_ + " · " + value["reason"], actor="human")
                    topic["resolved"] = value
                else:
                    if topic["resolved"] is None:
                        raise InvalidState("此议题还没有可撤回的决定。")
                    self._save_spec(job, {id_: None}, "人工重新打开 " + id_, actor="human")
                    topic["resolved"] = None
            else:
                raise InvalidReference("未知的小组讨论操作。")
            data["revision"] += 1
            self.pipeline._save(job)
        if resume:
            self.pipeline._spawn(key)
        return self.pipeline.public(key)
