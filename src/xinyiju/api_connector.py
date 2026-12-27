"""新书的那一条连接，名叫 api。型号写成“连接号/型号名”，连到哪里、什么写法、装得下多少，只认书里带的服务说明。

账上的整数是 Token：占额＝这一次输入上界＋输出封顶；实记＝对方报的输入（含缓存读写）＋输出（含思考）。
发送次序、停办的闸、写头以前算没发、以后说不清一律结果不明，都在 deepseek.exchange 那一段里。
"""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import socket
import time
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from typing import Any, Callable
from urllib.parse import urlsplit

from . import api_pace as pace
from . import api_protocols as protocols
from . import api_batch, batches, cache_policy, connections, deepseek, money_guard, pricing
from . import plan as plans
from .connector import (
    BATCH,
    NOW,
    BatchLink,
    Bound,
    CannotSend,
    ConnectorQueryResult,
    ConnectorRequest,
    ConnectorResponse,
    ModelConnector,
    ModelLimits,
    refusal,
)
from .credentials import KeyProblem, Secret
from .page_images import slimmer_png
from .registry import PROCESS_REGISTRY

NAME = "api"
_HEADER = "这次要办的单位（units）和材料（materials）："
# 每道工序回件大约写多少（报价那张表里的预计数）：只拿来估这一件要吃掉多少每分钟额度，不管占额
_EXPECTED_OUT = {process: out for process, _, _, out in pricing._SIZES.values()}


class ApiTransport:
    """照服务说明的地址连：https 校验证书；http 只许本机回环。不跟跳转，不看代理设置，不自己重试。"""

    def open(self, fact: dict[str, Any]) -> "ApiLink":
        url = urlsplit(connections.normalize_base(fact["base"]))
        if url.scheme == "https":
            connection: http.client.HTTPConnection = http.client.HTTPSConnection(
                url.hostname, url.port or 443, timeout=deepseek.CONNECT_SECONDS, context=deepseek.tls_context())
        else:
            connection = http.client.HTTPConnection(url.hostname, url.port or 80, timeout=deepseek.CONNECT_SECONDS)
        connection.set_debuglevel(0)
        connection.connect()
        # 一次性回话的写法要等对方全写完才有第一个字，几分钟没有动静是常事；免得路上的设备当成闲置掐断
        connection.sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        return ApiLink(connection)


class ApiLink(deepseek.Link):
    def begin(self, method_path: str, headers: dict[str, str]) -> None:
        self._post(method_path, headers)


# --- 发出以前算的 ---


def _room(process_name: str, step_no: int, units: list[Any], context: dict[str, Any]) -> tuple[int, int]:
    load = deepseek.load_of(process_name, units, context)
    return deepseek.max_tokens(process_name, step_no, load), deepseek.least_tokens(process_name, step_no, load)


def _size(fact: dict[str, Any], texts: list[str], parts: int, sizes: list[Any], room: int, least: int) -> dict[str, Any]:
    """这一件的几个数，和装不下是哪一种（装得下的是空）。派工、报价预核都走这里。"""
    images = len(sizes)
    protocols.need(fact, bool(images))
    seeing = bool(fact.get("sees_images"))
    pictures = sum(protocols.image_bound(fact, s) for s in sizes) if seeing else 0
    output, sent = protocols.output_bound(fact, room), sum(map(deepseek.fit_tokens, texts)) + pictures
    occupied = sent + deepseek.FRAME_TOKENS + deepseek.PART_TOKENS * parts  # 装不装得下连看不见的角色记号、分段一起算；估用量时不加
    limits = ModelLimits(fact["context_tokens"], fact["max_output_tokens"], seeing)
    kind, words = refusal(limits, output_tokens=output, images=images, least_tokens=least, input_tokens=occupied) or ("", "")
    return {"input": sent, "occupied": occupied, "text_room": room, "output": output, "least": least, "images": images, "input_bound": protocols.text_bound(texts, parts) + pictures,
            "context": limits.context_tokens, "max_output": limits.max_output_tokens, "kind": kind, "why": words}


def _check(fact: dict[str, Any], texts: list[str], parts: int, sizes: list[Any], room: int, least: int) -> tuple[int, int]:
    """装得下、看得了、写得完就交回（输入上界，输出封顶），不然抛 CannotSend。"""
    found = _size(fact, texts, parts, sizes, room, least)
    if found["kind"]:
        raise CannotSend(found["why"])
    return found["input_bound"], found["output"]


def _instructions(process_name: str, step_no: int) -> str:
    if process_name not in PROCESS_REGISTRY.list_names():
        return ""
    return PROCESS_REGISTRY.build_format_instructions(process_name, step_no=step_no)


def measure(fact: dict[str, Any], process_name: str, units: list[Any], materials: dict[str, Any], *,
            step_no: int = 1, images: int = 0) -> dict[str, Any]:
    """不发件、不要钥匙，把这一件的几个数全量出来，和 bound() 同一套算法。型号说明不齐的抛 CannotSend。

    input 是照估的输入，output 是要留的回件（思考关不掉的连思考），input_bound 是计费输入的硬上界；
    input_bound + output 就是占额。kind 写装不下是哪一种（图片、输出、总长、最低写量），装得下是空的。
    """
    wire = [u.to_wire_dict() if hasattr(u, "to_wire_dict") else u for u in units]
    given = deepseek.wire_materials(process_name, wire, materials)  # 照真发出去的写法量，译名表省写过的照省写的
    texts = [f"{_instructions(process_name, step_no)}{deepseek.more_words(deepseek.spoken(process_name), wire, given)}\n{deepseek._RULES}",
             f"{_HEADER}\n{deepseek._dumps({'units': wire, 'materials': given})}"]
    room, least = _room(process_name, step_no, wire, materials)
    return _size(fact, texts, 1 + 2 * images, [None] * images, room, least)


def capacity_problem(fact: dict[str, Any], process_name: str, units: list[Any], materials: dict[str, Any], *,
                     step_no: int = 1, images: int = 0) -> str | None:
    """能办交回空，不然交回说给读者听的话。"""
    try:
        return measure(fact, process_name, units, materials, step_no=step_no, images=images)["why"] or None
    except CannotSend as exc:
        return str(exc)


def bound_before(fact: dict[str, Any], process_name: str, units: list[Any], materials: dict[str, Any], *,
                 step_no: int = 1, images: int = 0) -> Bound:
    """交回这一件要占多少；不带图的和真发那一刻算的是同一个数。装不下的抛 CannotSend。"""
    got = measure(fact, process_name, units, materials, step_no=step_no, images=images)
    if got["kind"]:
        raise CannotSend(got["why"])
    return Bound(got["input_bound"], got["output"], got["input_bound"] + got["output"])


def largest_bound(fact: dict[str, Any], process_name: str) -> int | None:
    """这道工序一件小活（材料是空的、不带图）发一次大约占多少 Token，给建议上限用。缺容量的交回空。"""
    if protocols.missing(fact, False):
        return None
    output = protocols.output_bound(fact, deepseek.max_tokens(process_name))
    texts = [f"{_instructions(process_name, 1)}\n{deepseek._RULES}", _HEADER]
    return protocols.text_bound(texts, 1) + min(output, fact["max_output_tokens"])


def _png_size(head: bytes) -> tuple[int, int] | None:
    if not head.startswith(deepseek._KINDS[0][0]) or len(head) < 24:
        return None
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


class ApiConnector(ModelConnector):
    """一次只办一件；各家都查不到历史请求，query 永远如实说不知道。

    key(服务事实) 交回这条连接、这个地址的钥匙；services(书库) 交回 {型号引用: 服务事实}（含历史版本里有过的）；
    rates(型号引用) 交回当时的费率或空。
    """

    can_twin = True

    def __init__(self, *, key: Callable[[dict[str, Any]], Secret | None],
                 services: Callable[[Any], dict[str, dict[str, Any]]],
                 rates: Callable[[str], dict[str, Any] | None],
                 transport: Any = None, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, gates: dict | None = None,
                 heard: Callable[[dict[str, Any], str], None] = lambda fact, verdict: None,
                 known: Callable[[str], dict[str, Any] | None] | None = None) -> None:
        self._known = known or connections.snapshot  # 这台电脑上此刻的资料，只拿来看签过的那份还作不作数
        self._heard = heard  # 对方认不认这把钥匙，照实说给本机的连接状态；只有结论，没有原文
        self._sleep, self._gates = sleep, pace.GATES if gates is None else gates
        self._key, self._services, self._rates = key, services, rates
        self._transport = transport or ApiTransport()
        self._clock = clock
        self._store: Any = None
        self._slimmed: dict[str, bytes | None] = {}

    @property
    def name(self) -> str:
        return NAME

    def bind_book(self, store: Any) -> None:
        self._store = store

    def twin(self, store: Any) -> "ApiConnector":
        made = type(self)(key=self._key, services=self._services, rates=self._rates,
                          transport=self._transport, clock=self._clock, sleep=self._sleep, gates=self._gates, heard=self._heard, known=self._known)
        made.bind_book(store)
        return made

    def _fact(self, ref: str) -> dict[str, Any]:
        """书里这个引用的服务说明。样子不对、给读者看的域名和实际地址对不上的，一个字也不发。"""
        fact = None if self._store is None else self._services(self._store).get(ref)
        if fact is None:
            raise CannotSend(f"这本书里没有“{ref}”这个型号的服务说明，没有发送。请在“更换服务或模型”里重新确认一次")
        try:
            good = (fact["protocol"] in connections.PROTOCOLS and connections.normalize_base(fact["base"]) == fact["base"]
                    and fact["host"] == connections.host_of(fact["base"]) and isinstance(fact["label"], str)
                    and connections.split_ref(ref) == (fact["connection"], fact["model"]))
        except (KeyError, TypeError, ValueError):
            good = False
        if not good:
            raise CannotSend(f"这本书里“{ref}”的服务说明对不上（型号、地址或接收域名），没有发送。请在“更换服务或模型”里重新确认一次")
        if type(made := fact.get("format")) is int and made > connections.FORMAT:
            raise CannotSend(f"这本书里“{ref}”的服务说明不是这个版本的程序写的，不能识别，没有发送。请用写入它的那个版本继续")
        if made != connections.FORMAT or not connections.intact(fact):
            raise CannotSend(f"这本书里“{ref}”的服务说明和它的校验值对不上，像是被改过，没有发送。请在“更换服务或模型”里重新确认一次")
        if words := protocols.unadapted(fact):
            raise CannotSend(words)
        return fact

    def batch_why_not(self, model: str) -> str:
        try:
            return batches.lacking(self._fact(model))
        except CannotSend as exc:
            return str(exc)

    def batch_rules(self, model: str) -> dict[str, int | None]:
        return api_batch.rules(self._fact(model))

    def batch(self, model: str) -> BatchLink | None:
        fact = self._fact(model)
        if batches.lacking(fact):
            return None
        return api_batch.LINKS[fact["protocol"]](api_batch.Wire(fact, self._secret(fact), self._transport, self._clock, self._sleep))

    def batch_line(self, request: ConnectorRequest, key: str) -> bytes:
        """和即时发的走同一套核对，只是写进文件。"""
        fact = self._fact(request.model_name)
        bound = self._bound(fact, request)
        self._same_note(request.attempt_id, fact)
        if why := money_guard.stray(self._store, request.attempt_id, bound):
            raise CannotSend(why)
        return api_batch.LINKS[fact["protocol"]].line(key, self._body(fact, request, bound.output_tokens, cache_policy.reserved(self._store, request.attempt_id)))

    def batch_reply(self, attempt_id: str, model: str, data: bytes) -> ConnectorResponse:
        fact = self._fact(model)
        note = json.loads(self._store.conn.execute("SELECT detail_json FROM order_events WHERE attempt_id = ? AND event_type = 'gate_passed_and_reserved'", (attempt_id,)).fetchone()[0])
        price = note["money"]["rates"] if note.get("money") else connections.batch_price(fact.get("rates") or self._live(model))
        try:
            got = _without(self._read(attempt_id, fact, Bound(*note["bound"], sum(note["bound"])), 200, data, price, cached=bool(note.get("cache"))), _spelled(self._secret(fact).reveal()))
        except CannotSend:
            raise
        except Exception as exc:  # noqa: BLE001 - 看不懂的就是结果不明；异常的原话可能带着回件，不留
            return deepseek.unsent(attempt_id, "no_response", f"收到的回件看不懂（{type(exc).__name__}）")
        return got if got.usage is None else replace(got, usage={**got.usage, "办理方式": BATCH})

    def _still_good(self, ref: str, fact: dict[str, Any]) -> None:
        """签过的那份说明和这台电脑上此刻的资料比：换了接收方、能力变紧、调价、过期的，新件不发。只拦，不改书里的。"""
        try:
            now = self._known(ref)
            guarded = self._store is not None and money_guard.current(self._store) is not None  # 开着金额保护的，价由它照签过的核
            found = connections.changes(fact, now, prices=not guarded, batch=ref in batches.models(plans.current(self._store) if self._store is not None else None))
        except connections.ConnectionProblem as exc:
            raise CannotSend(f"连接表读不出来，核不了资料变没变，没有发送：{exc}") from None
        except Exception as exc:  # noqa: BLE001 - 比不出来就当成变了，不拿没核过的去发
            raise CannotSend(f"核不了“{ref}”的资料变没变（{type(exc).__name__}），没有发送") from None
        if found:
            raise CannotSend(f"{fact['label']}的 {fact['model']} 在你确认以后变了：{'；'.join(x['words'] for x in found)}。新的件没有发，发过的照原来的记着。"
                             "请在“更换服务或模型”里看过新的估算再确认")
        terms = cache_policy.signed(self._store, ref)  # 开没开金额保护都核：改回普通办法也是换方案，要读者重新看过
        if terms is not None and (words := cache_policy.broken(terms, fact, now)):
            raise CannotSend(f"你确认过用缓存，可是{words}，没有发送。请在“更换服务或模型”里照现在的重新确认一次；也可以选不用缓存")

    def refuses(self, model: str) -> str:
        """和领活同一套核查，给“继续以前看清单”用。"""
        try:
            self._still_good(model, self._fact(model))
        except CannotSend as exc:
            return str(exc)
        return ""

    def _same_note(self, attempt: str, fact: dict[str, Any]) -> None:
        """占额时照的是哪一版说明，发的时候还得是它：过了闸又换过单子的，占的数不是照新说明算的。没记下的（没走领活）不核。"""
        row = None if self._store is None else self._store.conn.execute(
            "SELECT detail_json FROM order_events WHERE attempt_id = ? AND event_type = 'gate_passed_and_reserved'", (attempt,)).fetchone()
        if row is not None and (json.loads(row[0]).get("资料版") or {}).get("digest") != fact.get("digest"):
            raise CannotSend(f"{fact['label']}的 {fact['model']} 过闸占额以后换过单子，这一件没有发，占着的放掉了。再点继续会照新单子重新算")

    def _price(self, ref: str, fact: dict[str, Any]) -> dict[str, Any] | None:
        """这一件照哪份价记：签过金额保护的照它，不然照书里那份说明，说明里没有价的照发出时填着的。发以前定下，回件到时不再看表。"""
        guard = None if self._store is None else money_guard.current(self._store)
        if guard is not None and ref in guard["rates"]:
            return guard["rates"][ref]
        return fact.get("rates") or self._live(ref)

    def _live(self, ref: str) -> dict[str, Any] | None:
        try:
            return self._rates(ref)
        except Exception:  # noqa: BLE001 - 费率只供参考，读不出不能耽误发件和收件
            return None

    def limits(self, model: str) -> ModelLimits | None:
        try:
            fact = self._fact(model)
        except CannotSend:
            return None
        known = (fact.get("context_tokens"), fact.get("max_output_tokens"), fact.get("sees_images"))
        return None if None in known else ModelLimits(*known)

    def service(self, model: str) -> dict[str, Any] | None:
        """给连接起的叫法不影响回件，不算在里面；程序自己外加的那几句话和思考字段算。"""
        try:
            fact = self._fact(model)
        except CannotSend:
            return None
        ways = [deepseek.OUR_WAY, _HEADER, protocols.thinking(fact)[0]]
        if more := [x for x in (fact.get("protocol_version"), fact.get("params")) if x and x != connections.VERSIONS[fact["protocol"]]]:
            ways.append(more)
        wrap = hashlib.sha256(json.dumps(ways, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
        # 只算管发到哪里、装得下多少的几项
        kept = ("connection", "protocol", "base", "host", "model", "sees_images", *connections.CAPACITY)
        return {**{k: fact[k] for k in kept if k in fact}, "wrap": wrap}

    def version(self, model: str) -> dict[str, Any] | None:
        """这一件照的是哪一版资料，和占额记在一起。"""
        try:
            fact = self._fact(model)
        except CannotSend:
            return None
        return {k: fact[k] for k in ("digest", "facts_version", "rates_version")}

    def rates(self, model: str) -> dict[str, Any] | None:
        return self._rates(model)

    def _secret(self, fact: dict[str, Any]) -> Secret:
        try:
            secret = self._key(fact)
        except KeyProblem as exc:
            raise CannotSend(f"{exc}。没有发送") from None
        if secret is None:
            raise CannotSend(f"{fact['label']}（{fact['host']}）现在没有 API 密钥。请先在工作台的“模型服务”里填上，再接着办。看进度不用密钥")
        return secret

    def _compose(self, request: ConnectorRequest) -> tuple[str, list[Any]]:
        registered = set() if self._store is None else {r[0] for r in self._store.conn.execute("SELECT original_id FROM originals")}
        return deepseek.compose(request, registered)

    def bound(self, request: ConnectorRequest) -> Bound:
        return self._bound(self._fact(request.model_name), request)

    def measure(self, request: ConnectorRequest) -> Bound:
        return self._measure(self._fact(request.model_name), request)

    def _bound(self, fact: dict[str, Any], request: ConnectorRequest, expected: dict[str, int] | None = None) -> Bound:
        """expected 给了的，顺手填上这一件大约要吃掉的每分钟额度（预计口径，不是占额那个最坏数）。"""
        if deepseek.broken_ceiling(self._store, NAME):
            raise CannotSend("先前有一件的用量超过了发送前计算的最高数，无法保证上限，这本书不再向外发送。"
                             "继续也不会发送。请保留书文件夹；看进度、自己修改译文、生成阅读版不受影响")
        self._secret(fact)
        self._still_good(request.model_name, fact)
        return self._measure(fact, request, expected, choosing=True)

    def _measure(self, fact: dict[str, Any], request: ConnectorRequest, expected: dict[str, int] | None = None, *, choosing: bool = False) -> Bound:
        system, parts = self._compose(request)
        texts = [system, *(p for p in parts if isinstance(p, str))]
        sizes, whole = self._look(fact, [p for p in parts if isinstance(p, deepseek.Picture)], sum(6 * len(t) for t in texts))
        room, least = _room(request.process_name, request.step_no, request.wire_units_dicts(), request.step_context)
        most, output = _check(fact, texts, len(parts), sizes, room, least)
        if expected is not None:
            sent = sum(map(deepseek.fit_tokens, texts)) + (sum(protocols.image_bound(fact, s) for s in sizes) if sizes else 0)
            back = min(output, _EXPECTED_OUT.get(request.process_name, 1500))
            expected.update(requests=1, tokens=sent + back, input_tokens=sent, output_tokens=back)
        return Bound(most, output, most + output, self._caching(fact, request, system) if choosing else None, whole + 4096)

    def _caching(self, fact: dict[str, Any], request: ConnectorRequest, system: str) -> dict[str, Any] | None:
        """这一件带不带缓存断点。签过的办法还作不作数，_still_good 已经先核过。"""
        terms = cache_policy.signed(self._store, request.model_name)
        if request.way != NOW and (fact.get("batch") or {}).get("with_cache") is not True:  # 折扣能不能和缓存叠着算没有写明的，批里不带，探路的照平常带
            if request.way == BATCH:
                return None
            request = replace(request, way=NOW)
        return None if terms is None else cache_policy.decide(self._store, terms, fact, request, system, self._clock())

    def _look(self, fact: dict[str, Any], pictures: list[Any], total: int) -> tuple[list[tuple[int, int] | None], int]:
        """占额以前照登记的大小和文件开头核每张图，交回各自的宽高，和正文一共至多几个字节。超了就停，不缩图。真字节发的时候再核一遍。"""
        protocol = fact["protocol"]
        limit_one, limit_all = protocols.MAX_IMAGE[protocol], protocols.MAX_BODY[protocol]
        most, edge, formats = protocols.picture_limits(fact, len(pictures))
        if most is not None and len(pictures) > most:
            raise CannotSend(f"这一步要发 {len(pictures)} 张图，{fact['label']}的 {fact['model']} 一次最多收 {most} 张，没有发送，也没有删图")
        sizes: list[tuple[int, int] | None] = []
        for p in pictures:
            row = self._store.conn.execute("SELECT rel_path, size_bytes FROM originals WHERE original_id = ?",
                                           (p.original_id,)).fetchone()
            size = 4 * ((int(row["size_bytes"]) + 2) // 3)
            if size > limit_one and (slim := self._slim(p.original_id, limit_one)) is not None:
                size = 4 * ((len(slim) + 2) // 3)
            total += size
            if size > limit_one:
                raise CannotSend(f"{p.words}有 {size / 1024 / 1024:.1f} 兆，超过 {fact['label']} 一张图能收的 "
                                 f"{limit_one // 1024 // 1024} 兆，没有发送，也没有缩图")
            try:
                with (self._store.book_dir / row["rel_path"]).open("rb") as f:
                    head = f.read(32)
            except OSError:
                head = b""  # 丢了的，派工发出以前会逐个核出来
            if head and deepseek._kind_of(head) not in formats:
                raise CannotSend(f"{p.words}不是能发的图片格式，没有发送")
            found = _png_size(head)
            if found and max(found) > edge:
                raise CannotSend(f"{p.words}的边长超过 {edge} 像素，没有发送，也没有缩图")
            sizes.append(found)
        if total > limit_all:
            raise CannotSend(f"这一步的图加起来有 {total // 1024 // 1024} 兆，超过一次能发的 {limit_all // 1024 // 1024} 兆，"
                             "没有发送，也没有缩图。请缩小这次办的范围")
        return sizes, total

    def _slim(self, original_id: str, limit: int) -> bytes | None:
        """这家嫌大的图，换一份像素不少、字节少的来发；存着的原图不动。同一张图发前核一次、发时用一次，只压一遍。"""
        if original_id not in self._slimmed:
            try:
                data = self._store.read_original_bytes(original_id)
            except Exception:  # noqa: BLE001 - 丢了坏了的，派工发出以前会逐个核出来
                return None
            if len(self._slimmed) >= 8:
                self._slimmed.pop(next(iter(self._slimmed)))
            self._slimmed[original_id] = slimmer_png(data, limit * 3 // 4)
        return self._slimmed[original_id]

    def reissue_question(self, reserved_micros: int, why: str) -> str:
        return (f"有一件发出去以后没有收到能用的回件（{why.rstrip('。')}）。对方办没办、收没收费，查不到，所以没有自动重发；"
                f"用量先按最高的 {reserved_micros} 个 Token 记着。光点继续不会补发它：批准补发，还是不再补发，要你对着这一件单独决定")

    # --- 发 ---

    def _body(self, fact: dict[str, Any], request: ConnectorRequest, output: int, cache: dict[str, Any] | None) -> bytes:
        system, parts = self._compose(request)
        if cache is not None and cache["prefix"] != cache_policy.prefix(fact, system, cache["ttl"]):
            raise CannotSend("过闸以后说明、型号或者地址变了，和占额时定的缓存办法对不上，没有发送")
        loaded: list[Any] = []
        for p in parts:
            if isinstance(p, str):
                loaded.append(p)
                continue
            data = self._store.read_original_bytes(p.original_id)  # 自带校验值核对
            if 4 * ((len(data) + 2) // 3) > (limit := protocols.MAX_IMAGE[fact["protocol"]]):
                data = self._slim(p.original_id, limit) or data
            kind = deepseek._kind_of(data)
            if kind is None:
                raise CannotSend(f"{p.words}不是能发的图片格式，没有发送")
            loaded.append((kind, data))
        ttl = None if cache is None else cache["ttl"]
        body = protocols.encode(fact, system, loaded, output, **({"cached": ttl} if ttl else {}))
        if protocols.marks_wrong(body, ttl):
            raise CannotSend("请求里的缓存标记和占额时定的对不上，没有发送。这是程序错误，继续也不会发送。请保留书文件夹")
        if money_guard.current(self._store) and (extra := protocols.unpriced(body, cached=ttl)):
            raise CannotSend(f"请求里带了占额没有算进去的计费项（{'、'.join(extra)}），开着金额保护，没有发送。这是程序错误，继续也不会发送。请保留书文件夹")
        if len(body) > protocols.MAX_BODY[fact["protocol"]]:
            raise CannotSend(f"这一步的材料有 {len(body) // 1024 // 1024} 兆，超过一次能发的大小，没有发送")
        return body

    def send(self, request: ConnectorRequest) -> ConnectorResponse:
        return self.send_guarded(request, nullcontext())

    def send_guarded(self, request: ConnectorRequest, gate: AbstractContextManager[None]) -> ConnectorResponse:
        attempt, expected = request.attempt_id, {}
        try:
            fact = self._fact(request.model_name)  # 只取这一次：发和收认同一份
            bound = self._bound(fact, request, expected)
            self._same_note(attempt, fact)
            if why := money_guard.stray(self._store, attempt, bound):
                raise CannotSend(why)
            secret = self._secret(fact)
            price = self._price(request.model_name, fact)
            cache = cache_policy.reserved(self._store, attempt)  # 带不带照过闸时记下的，不照这一刻重算
            body = self._body(fact, request, bound.output_tokens, cache)
            path = protocols.path(fact)
            headers = {**protocols.headers(fact, secret.reveal()), "Content-Length": str(len(body)), "Connection": "close"}
        except CannotSend as exc:
            return deepseek.unsent(attempt, "connector_unavailable", str(exc))
        except Exception as exc:  # noqa: BLE001 - 图读不出、库忙：还没有发，放额停下
            return deepseek.unsent(attempt, "connector_unavailable", f"拼请求时出错（{type(exc).__name__}），没有发送")
        pacer, ticket = self._wait_turn(fact, request, expected)
        try:
            self._still_good(request.model_name, fact)  # 排队可能等了几分钟，写请求头以前再看一眼
        except CannotSend as exc:
            pacer.done(ticket, replied=False, limits={})
            return deepseek.unsent(attempt, "connector_unavailable", str(exc))
        links: list[Any] = []

        def connect() -> Any:
            links.append(self._transport.open(fact))
            return links[0]

        replied, limits, retry, facts = False, {}, None, {}
        try:
            got = deepseek.exchange(attempt, fact["label"], connect, gate, lambda link: link.begin(path, headers), body,
                                    deepseek.total_seconds(bound.output_tokens), self._clock, facts)
            if not isinstance(got, ConnectorResponse):
                replied = True
                limits, retry = pace.read_headers(fact["protocol"], getattr(links[0], "headers", None) or {}, self._clock())
        finally:
            # 停办在写头以前跳出去的也要还票
            pacer.done(ticket, replied=replied, limits=limits)
        heard = getattr(links[0], "headers", None) or {} if links else {}
        if isinstance(got, ConnectorResponse):
            self._note_wire(request, facts, heard, None, secret)
            return got
        status, data, _ = got
        if status == 429:
            self._told_to_wait(pacer, fact, request, limits, retry)
        try:
            # 对方要是把钥匙抄回了回件里，进库以前抹掉；换了转义写法的，解开以后再抹一遍
            key = _spelled(secret.reveal())
            clean = key.sub(_BLANK, data.decode("latin-1")).encode("latin-1")
            response = _without(self._read(attempt, fact, bound, status, clean, price, cached=cache is not None), key)
        except Exception as exc:  # noqa: BLE001 - 已经发出去的，看不懂就是结果不明；异常的原话可能带着回件，不留
            response = deepseek.unsent(attempt, "no_response", f"收到的回件看不懂（{type(exc).__name__}）")
        if response.status != "ok":
            facts.update(stage="check", kind="bad_reply" if status == 200 else "http_error")
        self._note_wire(request, {**facts, "status": status, "received": len(data)}, heard, response.provider_request_id, secret)
        return response

    def _note_wire(self, request: ConnectorRequest, facts: dict[str, Any], headers: dict[str, str], in_reply: str | None, secret: Secret) -> None:
        """这一次的传输经过记进书里。只有步骤、类别和几个数，没有请求、回件和异常里的字；记不下不耽误收件和记账。"""
        number, source = pace.service_id(headers, in_reply, secret.reveal())
        pace.note(self._store, request.order_id, request.attempt_id, pace.WIRE, {**facts, "service_id": number, "service_id_from": source})

    # --- 每分钟额度 ---

    def _wait_turn(self, fact: dict[str, Any], request: ConnectorRequest, expected: dict[str, int]) -> tuple[pace.Gate, int]:
        """写请求头以前在小闸前等着。等着的时候书停了就不等了，接着走到停办那道闸，照发前取消放额。"""
        pacer = pace.gate_for(self._gates, fact["connection"], fact["base"])
        store, attempt, waited = self._store, request.attempt_id, []
        pacer.hold_until(pace.told_until(store, fact["connection"], fact["base"]))

        def stopped() -> bool:
            return store is not None and store.get_book_meta()["run_state"] != "running"

        def waiting(seconds: float) -> None:
            waited.append(seconds)
            pace.note(store, request.order_id, attempt, pace.WAITING, {"seconds": round(seconds, 1)})

        ticket = pacer.admit(fact["model"], expected, clock=self._clock, sleep=self._sleep, stopped=stopped, waiting=waiting)
        if waited:
            pace.note(store, request.order_id, attempt, pace.WAITED, {})
        return pacer, ticket

    def _told_to_wait(self, pacer: pace.Gate, fact: dict[str, Any], request: ConnectorRequest,
                      limits: dict[str, Any], retry: float | None) -> None:
        """429 带了 retry-after 或者用光的那种额度几时回满的，记下：读者点继续以后先等到那时候再发。"""
        now = self._clock()
        spent = [reset for left, reset, _ in limits.values() if left == 0]
        until = min(now + retry if retry is not None else max(spent, default=0.0), now + pace.LONGEST_TOLD)
        if until > now:
            pacer.hold_until(until)
            pace.note(self._store, request.order_id, request.attempt_id, pace.LIMITED,
                      {"connection": fact["connection"], "base": fact["base"], "until": until})

    def _read(self, attempt: str, fact: dict[str, Any], bound: Bound, status: int, data: bytes,
              price: dict[str, Any] | None, *, cached: bool = False) -> ConnectorResponse:
        who = fact["label"]
        if verdict := _verdict(status, data):
            self._heard(fact, verdict)
        if status != 200:
            if status in _REFUSED or 300 <= status < 400:
                if protocols.refusal_in_doubt(data):
                    return deepseek.unsent(attempt, "no_response",
                                           f"{who} 返回了自相矛盾或状态不明的错误（状态 {status}），说不清这一件办没办")
                words = who + " " + _REFUSED.get(status, f"要求转到别的地址（状态 {status}），没有跟过去，也没有办。请核对接口地址")
                return deepseek.unsent(attempt, "connector_unavailable", words)
            if status == 429:
                return deepseek.unsent(attempt, "no_response", f"{who} 限流（状态 429），未能确认这一件办没办，保留占额，不自动重发。"
                                       "接着办以前可以把同时发几件调小")
            return deepseek.unsent(attempt, "no_response", f"{who} 出了故障或未证明未受理（状态 {status}），说不清这一件办没办")
        reply = protocols.decode(fact, data, cached=cached)
        if reply.problem:
            return ConnectorResponse(attempt, "no_response", error_message=f"{who}：{reply.problem}",
                                     provider_request_id=reply.request_id)
        usage: dict[str, Any] = {"来源": f"{who} 回件报的用量", "原始": reply.raw_usage, "费率": price, "回报型号": reply.model,
                                 "资料版": fact["digest"]}
        if reply.extra:
            usage[protocols.EXTRA] = reply.extra
        total = None
        if reply.counts is None:
            usage["来源"] = f"用量账据不可信（{reply.why}），先按最高记"
        else:
            sent = reply.counts["input"] + reply.counts["cache_read"] + reply.counts["cache_write"]
            total = sent + reply.counts["output"]
            usage.update(reply.counts, total=total)
            if sent > bound.input_tokens or reply.counts["output"] > bound.output_tokens:
                usage[deepseek.BROKEN] = deepseek.BOUND_RULES  # 照实记账，和回件一起存下；以后就不再发
        return ConnectorResponse(attempt, "ok", raw_text=reply.text, refused=reply.refused, truncated=reply.truncated,
                                 usage=usage, actual_cost_micros=total, provider_request_id=reply.request_id)

    def query(self, attempt_id: str, provider_request_id: str | None = None) -> ConnectorQueryResult:
        return ConnectorQueryResult(attempt_id, "unknown")


_BLANK = "[key]"


def _spelled(secret: str) -> re.Pattern[str]:
    """这把钥匙抄在 JSON 里可能的写法：原样的，和逐字转义过的（\\/、\\u002f）；交件本身又是一份 JSON，斜杠会叠几层，也认。整把对上才算。"""
    def one(c: str) -> str:
        plain = r"\\{1,8}" if c == "\\" else r"\\{0,8}" + c if c in '/"' else re.escape(c)
        return rf"(?:{plain}|\\{{1,8}}u(?i:{ord(c):04x}))"

    return re.compile("".join(map(one, secret)))


def _without(response: ConnectorResponse, key: re.Pattern[str]) -> ConnectorResponse:
    """交进书里的每一处字都不带钥匙：正文、用量的原样和里面的名字、型号、说不清时的话。编号里夹着的，整个不要。"""
    def wipe(value: Any) -> Any:
        if isinstance(value, str):
            return key.sub(_BLANK, value)
        if isinstance(value, dict):
            return {wipe(k): wipe(v) for k, v in value.items()}
        return [wipe(v) for v in value] if isinstance(value, list) else value

    number = wipe(response.provider_request_id)
    return replace(response, raw_text=wipe(response.raw_text), usage=wipe(response.usage), error_message=wipe(response.error_message),
                   error_code=wipe(response.error_code), provider_request_id=None if number and _BLANK in number else number)


def _verdict(status: int, data: bytes) -> str:
    """这次回话说明这把钥匙怎样；说明不了的是空的。"""
    if status == 401:
        return "expired" if b"expired" in data.lower() else "refused"
    return {200: "ok", 403: "no_access", 404: "no_access"}.get(status, "")


_REFUSED = {  # 对方明说没有办，再发也一样：停下说明。话是固定的，不引对方的原文
    400: "说这次请求的写法或者材料不对，没有办（状态 400）。请核对模型名和接口写法；重发没有用",
    401: "不接受这个 API 密钥（状态 401）：填错了，或者已经作废。请换一个 API 密钥再接着办",
    402: "账户的余额不够，这一件没有办（状态 402）。请到对方平台看余额；充值或者换 API 密钥都由你自己办，办好的部分都在",
    403: "说这个 API 密钥没有权限（状态 403）。请换一个 API 密钥，或者换模型",
    404: "说没有这个接口或者模型（状态 404），没有办。请核对接口地址和模型名",
    413: "说这一件的材料太大（状态 413），没有办。请缩小这次办的页的范围",
    422: "说这次请求的写法或者材料不对，没有办（状态 422）。请核对模型名和接口写法；重发没有用",
}
