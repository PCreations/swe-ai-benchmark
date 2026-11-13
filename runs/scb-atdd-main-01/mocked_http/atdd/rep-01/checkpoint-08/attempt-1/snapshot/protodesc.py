"""Minimal pure-Python protobuf support: FileDescriptorSet parsing and
binary <-> JSON (proto3 JSON mapping) conversion driven by descriptors."""

import base64
import json
import math
import struct


class ProtoError(Exception):
    pass


# ---------------------------------------------------------------------------
# Wire format
# ---------------------------------------------------------------------------

def _varint(n):
    if n < 0:
        n += 1 << 64
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _read_varint(buf, i):
    shift = result = 0
    while True:
        if i >= len(buf):
            raise ProtoError("truncated varint")
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return result, i
        if shift >= 70:
            raise ProtoError("varint too long")


def iter_fields(buf):
    """Yield (field_number, wire_type, value) for a serialized message."""
    i, n = 0, len(buf)
    while i < n:
        key, i = _read_varint(buf, i)
        num, wt = key >> 3, key & 7
        if num == 0:
            raise ProtoError("invalid field number 0")
        if wt == 0:
            v, i = _read_varint(buf, i)
        elif wt == 1:
            if i + 8 > n:
                raise ProtoError("truncated fixed64")
            v = bytes(buf[i:i + 8])
            i += 8
        elif wt == 2:
            ln, i = _read_varint(buf, i)
            if i + ln > n:
                raise ProtoError("truncated length-delimited field")
            v = bytes(buf[i:i + ln])
            i += ln
        elif wt == 5:
            if i + 4 > n:
                raise ProtoError("truncated fixed32")
            v = bytes(buf[i:i + 4])
            i += 4
        else:
            raise ProtoError("unsupported wire type %d" % wt)
        yield num, wt, v


def _str(v):
    try:
        return v.decode("utf-8")
    except (AttributeError, UnicodeDecodeError):
        raise ProtoError("invalid string in descriptor")


# ---------------------------------------------------------------------------
# Descriptors
# ---------------------------------------------------------------------------

T_DOUBLE, T_FLOAT, T_INT64, T_UINT64, T_INT32, T_FIXED64, T_FIXED32, T_BOOL = 1, 2, 3, 4, 5, 6, 7, 8
T_STRING, T_GROUP, T_MESSAGE, T_BYTES, T_UINT32, T_ENUM, T_SFIXED32, T_SFIXED64 = 9, 10, 11, 12, 13, 14, 15, 16
T_SINT32, T_SINT64 = 17, 18
L_REPEATED = 3

_VARINT_TYPES = {T_INT64, T_UINT64, T_INT32, T_BOOL, T_UINT32, T_ENUM, T_SINT32, T_SINT64}
_FIXED64_TYPES = {T_DOUBLE, T_FIXED64, T_SFIXED64}
_FIXED32_TYPES = {T_FLOAT, T_FIXED32, T_SFIXED32}
_PACKABLE = _VARINT_TYPES | _FIXED64_TYPES | _FIXED32_TYPES
_INT64_JSON_STR = {T_INT64, T_UINT64, T_FIXED64, T_SFIXED64, T_SINT64}


def _camel(name):
    out, up = [], False
    for ch in name:
        if ch == "_":
            up = True
        elif up:
            out.append(ch.upper())
            up = False
        else:
            out.append(ch)
    return "".join(out)


class Field:
    def __init__(self, scope, buf):
        self.name = ""
        self.number = 0
        self.label = 1
        self.type = 0
        self.type_name = ""
        self.json_name = ""
        self.proto3_optional = False
        self.oneof_index = None
        self.packed = None
        self.scope = scope
        for num, wt, v in iter_fields(buf):
            if num == 1 and wt == 2:
                self.name = _str(v)
            elif num == 3 and wt == 0:
                self.number = v
            elif num == 4 and wt == 0:
                self.label = v
            elif num == 5 and wt == 0:
                self.type = v
            elif num == 6 and wt == 2:
                self.type_name = _str(v)
            elif num == 10 and wt == 2:
                self.json_name = _str(v)
            elif num == 9 and wt == 0:
                self.oneof_index = v
            elif num == 17 and wt == 0:
                self.proto3_optional = bool(v)
            elif num == 8 and wt == 2:
                for n2, w2, v2 in iter_fields(v):
                    if n2 == 2 and w2 == 0:
                        self.packed = bool(v2)
        if not self.name or self.number <= 0 or not (1 <= self.type <= 18):
            raise ProtoError("invalid field descriptor %r" % self.name)
        if not self.json_name:
            self.json_name = _camel(self.name)
        self.resolved = None  # Message or Enum

    @property
    def repeated(self):
        return self.label == L_REPEATED


class Enum:
    def __init__(self, full_name, buf):
        self.full_name = full_name
        self.by_name = {}
        self.by_number = {}
        for num, wt, v in iter_fields(buf):
            if num == 2 and wt == 2:
                name, number = "", 0
                for n2, w2, v2 in iter_fields(v):
                    if n2 == 1 and w2 == 2:
                        name = _str(v2)
                    elif n2 == 2 and w2 == 0:
                        number = v2 - (1 << 64) if v2 >= 1 << 63 else v2
                self.by_name[name] = number
                self.by_number.setdefault(number, name)


class Message:
    def __init__(self, full_name, syntax):
        self.full_name = full_name
        self.syntax = syntax
        self.fields = []
        self.by_number = {}
        self.by_json = {}
        self.map_entry = False


class Method:
    def __init__(self, service, name, input_type, output_type):
        self.service = service
        self.name = name
        self.input_type = input_type
        self.output_type = output_type
        self.input = None
        self.output = None


class DescriptorPool:
    def __init__(self):
        self.messages = {}
        self.enums = {}
        self.methods = {}  # (service, method) -> Method

    # -- loading ------------------------------------------------------------
    def add_set(self, data):
        files = []
        for num, wt, v in iter_fields(data):
            if num != 1 or wt != 2:
                raise ProtoError("not a FileDescriptorSet (field %d wire type %d)" % (num, wt))
            files.append(v)
        for f in files:
            self._add_file(f)

    def _add_file(self, buf):
        package, syntax = "", "proto2"
        msgs, enums, services = [], [], []
        name_seen = False
        for num, wt, v in iter_fields(buf):
            if num == 1 and wt == 2:
                _str(v)
                name_seen = True
            elif num == 2 and wt == 2:
                package = _str(v)
            elif num == 4 and wt == 2:
                msgs.append(v)
            elif num == 5 and wt == 2:
                enums.append(v)
            elif num == 6 and wt == 2:
                services.append(v)
            elif num == 12 and wt == 2:
                syntax = _str(v) or "proto2"
        if not name_seen:
            raise ProtoError("file descriptor without name")
        prefix = package + "." if package else ""
        for m in msgs:
            self._add_message(prefix, m, syntax)
        for e in enums:
            self._add_enum(prefix, e)
        for s in services:
            self._add_service(prefix, s)

    @staticmethod
    def _name_of(buf):
        for num, wt, v in iter_fields(buf):
            if num == 1 and wt == 2:
                return _str(v)
        raise ProtoError("descriptor without name")

    def _add_enum(self, prefix, buf):
        full = prefix + self._name_of(buf)
        self.enums[full] = Enum(full, buf)

    def _add_message(self, prefix, buf, syntax):
        full = prefix + self._name_of(buf)
        msg = Message(full, syntax)
        self.messages[full] = msg
        for num, wt, v in iter_fields(buf):
            if num == 2 and wt == 2:
                f = Field(full, v)
                msg.fields.append(f)
                msg.by_number[f.number] = f
                msg.by_json[f.json_name] = f
                msg.by_json.setdefault(f.name, f)
            elif num == 3 and wt == 2:
                self._add_message(full + ".", v, syntax)
            elif num == 4 and wt == 2:
                self._add_enum(full + ".", v)
            elif num == 7 and wt == 2:
                for n2, w2, v2 in iter_fields(v):
                    if n2 == 7 and w2 == 0:
                        msg.map_entry = bool(v2)

    def _add_service(self, prefix, buf):
        sname = prefix + self._name_of(buf)
        for num, wt, v in iter_fields(buf):
            if num == 2 and wt == 2:
                name = it = ot = ""
                for n2, w2, v2 in iter_fields(v):
                    if n2 == 1 and w2 == 2:
                        name = _str(v2)
                    elif n2 == 2 and w2 == 2:
                        it = _str(v2)
                    elif n2 == 3 and w2 == 2:
                        ot = _str(v2)
                self.methods[(sname, name)] = Method(sname, name, it, ot)

    def _lookup(self, name, scope, table):
        if name.startswith("."):
            return table.get(name[1:])
        parts = scope.split(".") if scope else []
        while True:
            cand = ".".join(parts + [name])
            if cand in table:
                return table[cand]
            if not parts:
                return None
            parts.pop()

    def link(self):
        """Resolve all type references; raise ProtoError on dangling ones."""
        for msg in self.messages.values():
            for f in msg.fields:
                if f.type in (T_MESSAGE, T_GROUP):
                    f.resolved = self._lookup(f.type_name, msg.full_name, self.messages)
                    if f.resolved is None:
                        raise ProtoError("unknown message type %r" % f.type_name)
                elif f.type == T_ENUM:
                    f.resolved = self._lookup(f.type_name, msg.full_name, self.enums)
                    if f.resolved is None:
                        raise ProtoError("unknown enum type %r" % f.type_name)
        for m in self.methods.values():
            m.input = self._lookup(m.input_type, "", self.messages)
            m.output = self._lookup(m.output_type, "", self.messages)

    def method(self, service, name):
        m = self.methods.get((service, name))
        if m is None or m.input is None or m.output is None:
            return None
        return m


def load_pool(paths):
    pool = DescriptorPool()
    for p in paths:
        with open(p, "rb") as fh:
            data = fh.read()
        try:
            pool.add_set(data)
        except ProtoError as e:
            raise ProtoError("%s: %s" % (p, e))
    pool.link()
    return pool


# ---------------------------------------------------------------------------
# Binary -> JSON
# ---------------------------------------------------------------------------

def _signed(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >= 1 << (bits - 1) else v


def _zigzag_dec(v):
    return (v >> 1) ^ -(v & 1)


def _float_json(x):
    if math.isnan(x):
        return "NaN"
    if math.isinf(x):
        return "Infinity" if x > 0 else "-Infinity"
    if x == int(x) and abs(x) < 1e17:
        return int(x) if not (x == 0 and math.copysign(1, x) < 0) else 0
    return x


def _scalar_from_wire(f, wt, v):
    t = f.type
    if t in _VARINT_TYPES:
        if wt != 0:
            raise ProtoError("wire type mismatch for %s" % f.name)
        if t == T_INT32:
            return _signed(v, 32)
        if t == T_INT64:
            return _signed(v, 64)
        if t == T_UINT32:
            return v & 0xFFFFFFFF
        if t == T_UINT64:
            return v & 0xFFFFFFFFFFFFFFFF
        if t == T_BOOL:
            return v != 0
        if t == T_ENUM:
            return _signed(v, 32)
        if t == T_SINT32:
            return _zigzag_dec(v & 0xFFFFFFFF)
        return _zigzag_dec(v)
    if t in _FIXED64_TYPES:
        if wt != 1:
            raise ProtoError("wire type mismatch for %s" % f.name)
        return struct.unpack("<" + {T_DOUBLE: "d", T_FIXED64: "Q", T_SFIXED64: "q"}[t], v)[0]
    if t in _FIXED32_TYPES:
        if wt != 5:
            raise ProtoError("wire type mismatch for %s" % f.name)
        return struct.unpack("<" + {T_FLOAT: "f", T_FIXED32: "I", T_SFIXED32: "i"}[t], v)[0]
    if wt != 2:
        raise ProtoError("wire type mismatch for %s" % f.name)
    if t == T_STRING:
        return v.decode("utf-8", "replace")
    if t == T_BYTES:
        return v
    return decode_message(f.resolved, v)


def _unpack(f, buf):
    out, i = [], 0
    if f.type in _VARINT_TYPES:
        while i < len(buf):
            v, i = _read_varint(buf, i)
            out.append(_scalar_from_wire(f, 0, v))
    else:
        size = 8 if f.type in _FIXED64_TYPES else 4
        wt = 1 if size == 8 else 5
        if len(buf) % size:
            raise ProtoError("bad packed field %s" % f.name)
        for j in range(0, len(buf), size):
            out.append(_scalar_from_wire(f, wt, buf[j:j + size]))
    return out


def decode_message(msg, buf):
    """Decode into a dict: field -> python value (list for repeated)."""
    vals = {}
    for num, wt, v in iter_fields(buf):
        f = msg.by_number.get(num)
        if f is None:
            continue
        if f.repeated:
            lst = vals.setdefault(f.number, [])
            if wt == 2 and f.type in _PACKABLE:
                lst.extend(_unpack(f, v))
            else:
                lst.append(_scalar_from_wire(f, wt, v))
        else:
            val = _scalar_from_wire(f, wt, v)
            if f.type == T_MESSAGE and f.number in vals:
                # merge semantics for repeated occurrences of a sub-message
                merged = dict(vals[f.number])
                merged.update(val)
                val = merged
            vals[f.number] = val
    return vals


def _value_json(f, v):
    t = f.type
    if t in (T_MESSAGE, T_GROUP):
        return message_to_obj(f.resolved, v)
    if t == T_ENUM:
        return f.resolved.by_number.get(v, v)
    if t == T_BYTES:
        return base64.b64encode(v).decode("ascii")
    if t in _INT64_JSON_STR:
        return str(v)
    if t in (T_DOUBLE, T_FLOAT):
        return _float_json(v)
    return v


def _is_default(f, v):
    if f.type in (T_MESSAGE, T_GROUP):
        return False
    if f.type == T_BYTES:
        return v == b""
    if f.type == T_STRING:
        return v == ""
    if f.type == T_BOOL:
        return v is False
    return v == 0


def message_to_obj(msg, vals):
    out = {}
    if msg.map_entry:
        pass
    for f in msg.fields:
        if f.number not in vals:
            continue
        v = vals[f.number]
        if f.repeated:
            if f.type == T_MESSAGE and f.resolved.map_entry:
                kf = f.resolved.by_number.get(1)
                vf = f.resolved.by_number.get(2)
                m = {}
                for entry in v:
                    k = entry.get(1, _zero(kf))
                    k = ("true" if k else "false") if isinstance(k, bool) else str(k)
                    m[k] = _value_json(vf, entry[2]) if 2 in entry else _zero_json(vf)
                out[f.json_name] = m
            else:
                out[f.json_name] = [_value_json(f, x) for x in v]
            continue
        explicit = (msg.syntax != "proto3" or f.proto3_optional or f.oneof_index is not None)
        if not explicit and _is_default(f, v):
            continue
        out[f.json_name] = _value_json(f, v)
    return out


def _zero(f):
    if f is None:
        return ""
    if f.type == T_STRING:
        return ""
    if f.type == T_BOOL:
        return False
    if f.type == T_BYTES:
        return b""
    return 0


def _zero_json(f):
    if f.type in (T_MESSAGE, T_GROUP):
        return {}
    if f.type == T_ENUM:
        return f.resolved.by_number.get(0, 0)
    return _value_json(f, _zero(f))


def binary_to_json(msg, buf):
    obj = message_to_obj(msg, decode_message(msg, buf))
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------------------
# JSON -> Binary
# ---------------------------------------------------------------------------

def _to_int(f, v, lo, hi):
    if isinstance(v, bool):
        raise ProtoError("invalid value for %s" % f.name)
    if isinstance(v, str):
        try:
            v = int(v.strip())
        except ValueError:
            try:
                fv = float(v)
            except ValueError:
                raise ProtoError("invalid integer for %s: %r" % (f.name, v))
            v = fv
    if isinstance(v, float):
        if v != int(v):
            raise ProtoError("non-integer value for %s" % f.name)
        v = int(v)
    if not isinstance(v, int):
        raise ProtoError("invalid integer for %s" % f.name)
    if v < lo or v > hi:
        raise ProtoError("value out of range for %s" % f.name)
    return v


def _to_float(f, v):
    if isinstance(v, bool):
        raise ProtoError("invalid value for %s" % f.name)
    if isinstance(v, str):
        if v == "NaN":
            return float("nan")
        if v == "Infinity":
            return float("inf")
        if v == "-Infinity":
            return float("-inf")
        try:
            return float(v)
        except ValueError:
            raise ProtoError("invalid number for %s" % f.name)
    if isinstance(v, (int, float)):
        return float(v)
    raise ProtoError("invalid number for %s" % f.name)


I32 = (-(1 << 31), (1 << 31) - 1)
I64 = (-(1 << 63), (1 << 63) - 1)
U32 = (0, (1 << 32) - 1)
U64 = (0, (1 << 64) - 1)


def _encode_scalar_raw(f, v):
    """Return (wire_type, bytes_without_key)."""
    t = f.type
    if t == T_INT32:
        return 0, _varint(_to_int(f, v, *I32))
    if t == T_INT64:
        return 0, _varint(_to_int(f, v, *I64))
    if t == T_UINT32:
        return 0, _varint(_to_int(f, v, *U32))
    if t == T_UINT64:
        return 0, _varint(_to_int(f, v, *U64))
    if t == T_SINT32:
        n = _to_int(f, v, *I32)
        return 0, _varint(((n << 1) ^ (n >> 31)) & 0xFFFFFFFF)
    if t == T_SINT64:
        n = _to_int(f, v, *I64)
        return 0, _varint(((n << 1) ^ (n >> 63)) & 0xFFFFFFFFFFFFFFFF)
    if t == T_BOOL:
        if isinstance(v, str) and v in ("true", "false"):
            v = v == "true"
        if not isinstance(v, bool):
            raise ProtoError("invalid bool for %s" % f.name)
        return 0, _varint(1 if v else 0)
    if t == T_ENUM:
        if isinstance(v, str):
            if v not in f.resolved.by_name:
                raise ProtoError("unknown enum value %r for %s" % (v, f.name))
            n = f.resolved.by_name[v]
        else:
            n = _to_int(f, v, *I32)
        return 0, _varint(n)
    if t == T_DOUBLE:
        return 1, struct.pack("<d", _to_float(f, v))
    if t == T_FLOAT:
        return 5, struct.pack("<f", _to_float(f, v))
    if t == T_FIXED64:
        return 1, struct.pack("<Q", _to_int(f, v, *U64))
    if t == T_SFIXED64:
        return 1, struct.pack("<q", _to_int(f, v, *I64))
    if t == T_FIXED32:
        return 5, struct.pack("<I", _to_int(f, v, *U32))
    if t == T_SFIXED32:
        return 5, struct.pack("<i", _to_int(f, v, *I32))
    if t == T_STRING:
        if not isinstance(v, str):
            raise ProtoError("invalid string for %s" % f.name)
        b = v.encode("utf-8")
        return 2, _varint(len(b)) + b
    if t == T_BYTES:
        if not isinstance(v, str):
            raise ProtoError("invalid bytes for %s" % f.name)
        s = v.replace("-", "+").replace("_", "/")
        s += "=" * (-len(s) % 4)
        try:
            b = base64.b64decode(s)
        except ValueError:
            raise ProtoError("invalid base64 for %s" % f.name)
        return 2, _varint(len(b)) + b
    if t in (T_MESSAGE, T_GROUP):
        if not isinstance(v, dict):
            raise ProtoError("expected object for %s" % f.name)
        b = obj_to_binary(f.resolved, v)
        return 2, _varint(len(b)) + b
    raise ProtoError("unsupported field type for %s" % f.name)


def _key(f, wt):
    return _varint(f.number << 3 | wt)


def _map_key_value(kf, k):
    if kf.type == T_BOOL:
        return k == "true"
    if kf.type == T_STRING:
        return k
    return k  # numeric keys are accepted as strings by _to_int


def obj_to_binary(msg, obj):
    if not isinstance(obj, dict):
        raise ProtoError("expected JSON object for %s" % msg.full_name)
    parts = []
    for k, v in obj.items():
        f = msg.by_json.get(k)
        if f is None:
            raise ProtoError("unknown field %r in %s" % (k, msg.full_name))
        if v is None:
            continue
        if f.repeated:
            if f.type == T_MESSAGE and f.resolved.map_entry:
                if not isinstance(v, dict):
                    raise ProtoError("expected object for map %s" % f.name)
                kf = f.resolved.by_number[1]
                vf = f.resolved.by_number[2]
                for mk, mv in v.items():
                    wk, bk = _encode_scalar_raw(kf, _map_key_value(kf, mk))
                    wv, bv = _encode_scalar_raw(vf, mv)
                    entry = _key(kf, wk) + bk + _key(vf, wv) + bv
                    parts.append(_key(f, 2) + _varint(len(entry)) + entry)
                continue
            if not isinstance(v, list):
                raise ProtoError("expected array for %s" % f.name)
            packed = f.type in _PACKABLE and (f.packed if f.packed is not None
                                              else msg.syntax == "proto3")
            if packed:
                if v:
                    body = b"".join(_encode_scalar_raw(f, x)[1] for x in v)
                    parts.append(_key(f, 2) + _varint(len(body)) + body)
            else:
                for x in v:
                    if x is None:
                        continue
                    wt, b = _encode_scalar_raw(f, x)
                    parts.append(_key(f, wt) + b)
            continue
        wt, b = _encode_scalar_raw(f, v)
        parts.append(_key(f, wt) + b)
    return b"".join(parts)


def json_to_binary(msg, text):
    try:
        obj = json.loads(text) if text.strip() else {}
    except ValueError as e:
        raise ProtoError("invalid JSON payload: %s" % e)
    return obj_to_binary(msg, obj)
