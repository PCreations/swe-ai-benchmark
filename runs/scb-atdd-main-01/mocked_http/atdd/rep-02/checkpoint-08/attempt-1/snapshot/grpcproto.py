"""Dependency-free gRPC support for hmock.

* protobuf descriptor-set parsing (FileDescriptorSet) and a dynamic protobuf <-> JSON codec
  following the proto3 JSON mapping for the common cases;
* HPACK (RFC 7541) encoder/decoder including Huffman decoding;
* a small HTTP/2 cleartext (prior knowledge) server for unary gRPC calls.
"""
import base64
import math
import socket
import struct
import threading
import urllib.parse


class ProtoError(Exception):
    pass


# ---------------------------------------------------------------------------
# protobuf wire format
# ---------------------------------------------------------------------------

WT_VARINT, WT_I64, WT_LEN, WT_SGROUP, WT_EGROUP, WT_I32 = 0, 1, 2, 3, 4, 5


def _read_varint(data, i):
    shift = 0
    result = 0
    n = len(data)
    while True:
        if i >= n:
            raise ProtoError("truncated varint")
        b = data[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result & ((1 << 64) - 1), i
        shift += 7
        if shift >= 70:
            raise ProtoError("varint too long")


def iter_fields(data):
    """Yield (field_number, wire_type, value) for a serialized message."""
    i = 0
    n = len(data)
    while i < n:
        key, i = _read_varint(data, i)
        num, wt = key >> 3, key & 7
        if num == 0:
            raise ProtoError("invalid field number 0")
        if wt == WT_VARINT:
            val, i = _read_varint(data, i)
        elif wt == WT_I64:
            if i + 8 > n:
                raise ProtoError("truncated fixed64")
            val = bytes(data[i:i + 8])
            i += 8
        elif wt == WT_LEN:
            ln, i = _read_varint(data, i)
            if i + ln > n:
                raise ProtoError("truncated length-delimited field")
            val = bytes(data[i:i + ln])
            i += ln
        elif wt == WT_I32:
            if i + 4 > n:
                raise ProtoError("truncated fixed32")
            val = bytes(data[i:i + 4])
            i += 4
        elif wt == WT_SGROUP:
            # skip the whole group
            depth = 1
            while depth:
                k, i = _read_varint(data, i)
                w = k & 7
                if w == WT_SGROUP:
                    depth += 1
                elif w == WT_EGROUP:
                    depth -= 1
                elif w == WT_VARINT:
                    _, i = _read_varint(data, i)
                elif w == WT_I64:
                    i += 8
                elif w == WT_I32:
                    i += 4
                elif w == WT_LEN:
                    ln, i = _read_varint(data, i)
                    i += ln
                else:
                    raise ProtoError(f"invalid wire type {w}")
                if i > n:
                    raise ProtoError("truncated group")
            continue
        else:
            raise ProtoError(f"invalid wire type {wt}")
        yield num, wt, val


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


def _tag(num, wt):
    return _varint((num << 3) | wt)


# ---------------------------------------------------------------------------
# descriptors
# ---------------------------------------------------------------------------

T_DOUBLE, T_FLOAT, T_INT64, T_UINT64, T_INT32, T_FIXED64, T_FIXED32, T_BOOL, T_STRING, \
    T_GROUP, T_MESSAGE, T_BYTES, T_UINT32, T_ENUM, T_SFIXED32, T_SFIXED64, T_SINT32, \
    T_SINT64 = range(1, 19)
LABEL_OPTIONAL, LABEL_REQUIRED, LABEL_REPEATED = 1, 2, 3

VARINT_TYPES = {T_INT64, T_UINT64, T_INT32, T_BOOL, T_UINT32, T_ENUM, T_SINT32, T_SINT64}
I64_TYPES = {T_DOUBLE, T_FIXED64, T_SFIXED64}
I32_TYPES = {T_FLOAT, T_FIXED32, T_SFIXED32}
PACKABLE = VARINT_TYPES | I64_TYPES | I32_TYPES


def _str(val, wt, what):
    if wt != WT_LEN:
        raise ProtoError(f"{what}: expected string")
    try:
        return val.decode("utf-8")
    except UnicodeDecodeError:
        raise ProtoError(f"{what}: invalid utf-8")


def _int(val, wt, what):
    if wt != WT_VARINT:
        raise ProtoError(f"{what}: expected varint")
    return val


def _sub(val, wt, what):
    if wt != WT_LEN:
        raise ProtoError(f"{what}: expected message")
    return val


def _camel(name):
    out = []
    upper = False
    for c in name:
        if c == "_":
            upper = True
        elif upper:
            out.append(c.upper())
            upper = False
        else:
            out.append(c)
    return "".join(out)


class FieldDesc:
    def __init__(self):
        self.name = ""
        self.number = 0
        self.label = LABEL_OPTIONAL
        self.type = 0
        self.type_name = ""
        self.json_name = ""
        self.packed = None
        self.proto3_optional = False
        self.scope = ""
        self.message = None  # resolved MessageDesc
        self.enum = None  # resolved EnumDesc


class MessageDesc:
    def __init__(self, full_name, proto3):
        self.full_name = full_name
        self.proto3 = proto3
        self.fields = []
        self.by_number = {}
        self.by_key = {}
        self.map_entry = False


class EnumDesc:
    def __init__(self, full_name):
        self.full_name = full_name
        self.by_number = {}
        self.by_name = {}


class DescriptorPool:
    def __init__(self):
        self.messages = {}
        self.enums = {}
        self.methods = {}  # (service, method) -> (input full name, output full name)
        self.files = 0

    # -- loading -------------------------------------------------------------

    def add_file_set(self, data):
        files = []
        for num, wt, val in iter_fields(data):
            if num == 1:
                files.append(_sub(val, wt, "FileDescriptorSet.file"))
        if not files:
            raise ProtoError("descriptor set contains no files")
        for f in files:
            self._add_file(f)
        self._resolve()

    def _add_file(self, data):
        name = ""
        package = ""
        msgs, enums, services = [], [], []
        syntax = ""
        for num, wt, val in iter_fields(data):
            if num == 1:
                name = _str(val, wt, "file.name")
            elif num == 2:
                package = _str(val, wt, "file.package")
            elif num == 4:
                msgs.append(_sub(val, wt, "file.message_type"))
            elif num == 5:
                enums.append(_sub(val, wt, "file.enum_type"))
            elif num == 6:
                services.append(_sub(val, wt, "file.service"))
            elif num == 12:
                syntax = _str(val, wt, "file.syntax")
        if not name:
            raise ProtoError("file descriptor without a name")
        proto3 = syntax == "proto3"
        prefix = package + "." if package else ""
        for m in msgs:
            self._add_message(m, prefix, proto3)
        for e in enums:
            self._add_enum(e, prefix)
        for s in services:
            self._add_service(s, prefix)
        self.files += 1

    def _add_message(self, data, prefix, proto3):
        name = ""
        fields, nested, enums = [], [], []
        map_entry = False
        for num, wt, val in iter_fields(data):
            if num == 1:
                name = _str(val, wt, "message.name")
            elif num == 2:
                fields.append(_sub(val, wt, "message.field"))
            elif num == 3:
                nested.append(_sub(val, wt, "message.nested_type"))
            elif num == 4:
                enums.append(_sub(val, wt, "message.enum_type"))
            elif num == 7:
                for n2, w2, v2 in iter_fields(_sub(val, wt, "message.options")):
                    if n2 == 7 and w2 == WT_VARINT:
                        map_entry = bool(v2)
        if not name:
            raise ProtoError("message descriptor without a name")
        full = prefix + name
        md = MessageDesc(full, proto3)
        md.map_entry = map_entry
        for fdata in fields:
            fd = self._parse_field(fdata, full)
            md.fields.append(fd)
            md.by_number[fd.number] = fd
            md.by_key[fd.json_name] = fd
            md.by_key.setdefault(fd.name, fd)
        self.messages[full] = md
        for n in nested:
            self._add_message(n, full + ".", proto3)
        for e in enums:
            self._add_enum(e, full + ".")

    @staticmethod
    def _parse_field(data, scope):
        fd = FieldDesc()
        fd.scope = scope
        for num, wt, val in iter_fields(data):
            if num == 1:
                fd.name = _str(val, wt, "field.name")
            elif num == 3:
                fd.number = _int(val, wt, "field.number")
            elif num == 4:
                fd.label = _int(val, wt, "field.label")
            elif num == 5:
                fd.type = _int(val, wt, "field.type")
            elif num == 6:
                fd.type_name = _str(val, wt, "field.type_name")
            elif num == 10:
                fd.json_name = _str(val, wt, "field.json_name")
            elif num == 8:
                for n2, w2, v2 in iter_fields(_sub(val, wt, "field.options")):
                    if n2 == 2 and w2 == WT_VARINT:
                        fd.packed = bool(v2)
            elif num == 17:
                fd.proto3_optional = bool(_int(val, wt, "field.proto3_optional"))
        if not fd.name or fd.number <= 0:
            raise ProtoError("invalid field descriptor")
        if fd.type == 0:
            fd.type = T_MESSAGE if fd.type_name else 0
        if not 1 <= fd.type <= 18:
            raise ProtoError(f"field {fd.name}: invalid type {fd.type}")
        if not fd.json_name:
            fd.json_name = _camel(fd.name)
        return fd

    def _add_enum(self, data, prefix):
        name = ""
        ed = None
        values = []
        for num, wt, val in iter_fields(data):
            if num == 1:
                name = _str(val, wt, "enum.name")
            elif num == 2:
                values.append(_sub(val, wt, "enum.value"))
        if not name:
            raise ProtoError("enum descriptor without a name")
        ed = EnumDesc(prefix + name)
        for v in values:
            vname, vnum = "", 0
            for n2, w2, v2 in iter_fields(v):
                if n2 == 1:
                    vname = _str(v2, w2, "enum_value.name")
                elif n2 == 2:
                    vnum = _signed32(_int(v2, w2, "enum_value.number"))
            ed.by_name[vname] = vnum
            ed.by_number.setdefault(vnum, vname)
        self.enums[ed.full_name] = ed

    def _add_service(self, data, prefix):
        name = ""
        methods = []
        for num, wt, val in iter_fields(data):
            if num == 1:
                name = _str(val, wt, "service.name")
            elif num == 2:
                methods.append(_sub(val, wt, "service.method"))
        if not name:
            raise ProtoError("service descriptor without a name")
        for m in methods:
            mname, inp, out = "", "", ""
            for n2, w2, v2 in iter_fields(m):
                if n2 == 1:
                    mname = _str(v2, w2, "method.name")
                elif n2 == 2:
                    inp = _str(v2, w2, "method.input_type")
                elif n2 == 3:
                    out = _str(v2, w2, "method.output_type")
            if not mname or not inp or not out:
                raise ProtoError("invalid method descriptor")
            self.methods[(prefix + name, mname)] = (inp, out, prefix + name)

    def _lookup(self, type_name, scope, table):
        if type_name.startswith("."):
            return table.get(type_name[1:])
        parts = scope.split(".") if scope else []
        while True:
            cand = ".".join(parts + [type_name])
            if cand in table:
                return table[cand]
            if not parts:
                return None
            parts.pop()

    def _resolve(self):
        for md in self.messages.values():
            for fd in md.fields:
                if fd.type in (T_MESSAGE, T_GROUP):
                    fd.message = self._lookup(fd.type_name, md.full_name, self.messages)
                elif fd.type == T_ENUM:
                    fd.enum = self._lookup(fd.type_name, md.full_name, self.enums)

    # -- access --------------------------------------------------------------

    def method(self, service, method):
        """Return (input MessageDesc, output MessageDesc) or raise ProtoError."""
        entry = self.methods.get((service, method))
        if entry is None:
            raise ProtoError(f"method {service}/{method} not found in descriptor sets")
        inp, out, svc = entry
        im = self._lookup(inp, svc, self.messages)
        om = self._lookup(out, svc, self.messages)
        if im is None or om is None:
            raise ProtoError(f"message types for {service}/{method} not found")
        return im, om


def load_descriptor_sets(paths):
    pool = DescriptorPool()
    for p in paths:
        try:
            with open(p, "rb") as f:
                data = f.read()
        except OSError as e:
            raise ProtoError(f"cannot read descriptor set {p!r}: {e}")
        try:
            pool.add_file_set(data)
        except ProtoError as e:
            raise ProtoError(f"invalid descriptor set {p!r}: {e}")
    return pool


# ---------------------------------------------------------------------------
# protobuf -> JSON
# ---------------------------------------------------------------------------

def _signed32(v):
    v &= 0xFFFFFFFF
    return v - (1 << 32) if v >= 1 << 31 else v


def _signed64(v):
    v &= (1 << 64) - 1
    return v - (1 << 64) if v >= 1 << 63 else v


def _unzigzag(v):
    return (v >> 1) ^ -(v & 1)


def _json_float(x):
    if math.isnan(x):
        return "NaN"
    if math.isinf(x):
        return "Infinity" if x > 0 else "-Infinity"
    if x == int(x) and abs(x) < 1e17:
        return int(x) if not (x == 0 and math.copysign(1, x) < 0) else 0
    return x


def _scalar_from_wire(fd, wt, val):
    t = fd.type
    if t in VARINT_TYPES:
        if wt != WT_VARINT:
            raise ProtoError(f"field {fd.name}: wire type mismatch")
        if t == T_INT32:
            return _signed32(val)
        if t == T_INT64:
            return str(_signed64(val))
        if t == T_UINT32:
            return val & 0xFFFFFFFF
        if t == T_UINT64:
            return str(val)
        if t == T_SINT32:
            return _unzigzag(val & 0xFFFFFFFF)
        if t == T_SINT64:
            return str(_unzigzag(val))
        if t == T_BOOL:
            return bool(val)
        num = _signed32(val)
        if fd.enum is not None and num in fd.enum.by_number:
            return fd.enum.by_number[num]
        return num
    if t in I64_TYPES:
        if wt != WT_I64:
            raise ProtoError(f"field {fd.name}: wire type mismatch")
        if t == T_DOUBLE:
            return _json_float(struct.unpack("<d", val)[0])
        if t == T_FIXED64:
            return str(struct.unpack("<Q", val)[0])
        return str(struct.unpack("<q", val)[0])
    if t in I32_TYPES:
        if wt != WT_I32:
            raise ProtoError(f"field {fd.name}: wire type mismatch")
        if t == T_FLOAT:
            return _json_float(struct.unpack("<f", val)[0])
        if t == T_FIXED32:
            return struct.unpack("<I", val)[0]
        return struct.unpack("<i", val)[0]
    if wt != WT_LEN:
        raise ProtoError(f"field {fd.name}: wire type mismatch")
    if t == T_STRING:
        return val.decode("utf-8", errors="replace")
    if t == T_BYTES:
        return base64.b64encode(val).decode("ascii")
    if t == T_MESSAGE:
        if fd.message is None:
            raise ProtoError(f"field {fd.name}: unresolved type {fd.type_name}")
        return decode_message(fd.message, val)
    raise ProtoError(f"field {fd.name}: unsupported type")


def _unpack(fd, data):
    out = []
    i = 0
    n = len(data)
    t = fd.type
    while i < n:
        if t in VARINT_TYPES:
            v, i = _read_varint(data, i)
            out.append(_scalar_from_wire(fd, WT_VARINT, v))
        elif t in I64_TYPES:
            if i + 8 > n:
                raise ProtoError("truncated packed field")
            out.append(_scalar_from_wire(fd, WT_I64, data[i:i + 8]))
            i += 8
        else:
            if i + 4 > n:
                raise ProtoError("truncated packed field")
            out.append(_scalar_from_wire(fd, WT_I32, data[i:i + 4]))
            i += 4
    return out


def _is_default(v):
    return v in (0, "", False, "0") or v == 0.0


def decode_message(md, data):
    """Decode a serialized message into a JSON-compatible dict."""
    values = {}
    for num, wt, val in iter_fields(data):
        fd = md.by_number.get(num)
        if fd is None:
            continue
        if fd.label == LABEL_REPEATED:
            lst = values.setdefault(fd.number, [])
            if wt == WT_LEN and fd.type in PACKABLE:
                lst.extend(_unpack(fd, val))
            else:
                lst.append(_scalar_from_wire(fd, wt, val))
        else:
            v = _scalar_from_wire(fd, wt, val)
            prev = values.get(fd.number)
            if isinstance(prev, dict) and isinstance(v, dict):
                prev.update(v)
            else:
                values[fd.number] = v
    out = {}
    for fd in sorted(md.fields, key=lambda f: f.number):
        if fd.number not in values:
            continue
        v = values[fd.number]
        if fd.label == LABEL_REPEATED and fd.message is not None and fd.message.map_entry:
            m = {}
            for entry in v:
                key = entry.get("key", "")
                if isinstance(key, bool):
                    key = "true" if key else "false"
                m[str(key)] = entry.get("value", _map_default(fd.message))
            v = m
        elif (md.proto3 and fd.label != LABEL_REPEATED and not fd.proto3_optional
              and fd.type not in (T_MESSAGE, T_GROUP)
              and ((fd.type == T_ENUM and v in (0, _enum_zero(fd)))
                   or (fd.type != T_ENUM and _is_default(v)))):
            continue
        out[fd.json_name] = v
    return out


def _enum_zero(fd):
    if fd.enum is not None and 0 in fd.enum.by_number:
        return fd.enum.by_number[0]
    return 0


def _map_default(entry_md):
    vf = entry_md.by_number.get(2)
    if vf is None:
        return None
    if vf.type == T_MESSAGE:
        return {}
    if vf.type in (T_STRING, T_BYTES):
        return ""
    if vf.type == T_BOOL:
        return False
    if vf.type in (T_INT64, T_UINT64, T_FIXED64, T_SFIXED64, T_SINT64):
        return "0"
    if vf.type == T_ENUM:
        return _enum_zero(vf)
    return 0


# ---------------------------------------------------------------------------
# JSON -> protobuf
# ---------------------------------------------------------------------------

def _to_int(fd, v):
    if isinstance(v, bool):
        raise ProtoError(f"field {fd.name}: expected integer, got bool")
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if v.is_integer():
            return int(v)
        raise ProtoError(f"field {fd.name}: expected integer, got {v!r}")
    if isinstance(v, str):
        try:
            return int(v.strip())
        except ValueError:
            try:
                f = float(v)
            except ValueError:
                raise ProtoError(f"field {fd.name}: invalid integer {v!r}")
            if f.is_integer():
                return int(f)
            raise ProtoError(f"field {fd.name}: invalid integer {v!r}")
    raise ProtoError(f"field {fd.name}: expected integer")


def _to_float(fd, v):
    if isinstance(v, bool):
        raise ProtoError(f"field {fd.name}: expected number")
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip()
        special = {"NaN": math.nan, "Infinity": math.inf, "-Infinity": -math.inf}
        if s in special:
            return special[s]
        try:
            return float(s)
        except ValueError:
            pass
    raise ProtoError(f"field {fd.name}: invalid number {v!r}")


def _encode_scalar(fd, v):
    """Return (wire_type, raw bytes without tag)."""
    t = fd.type
    if t == T_BOOL:
        if isinstance(v, str) and v in ("true", "false"):
            v = v == "true"
        if not isinstance(v, bool):
            raise ProtoError(f"field {fd.name}: expected bool")
        return WT_VARINT, _varint(1 if v else 0)
    if t == T_ENUM:
        if isinstance(v, str) and fd.enum is not None and v in fd.enum.by_name:
            n = fd.enum.by_name[v]
        else:
            n = _to_int(fd, v)
        return WT_VARINT, _varint(n)
    if t in (T_INT32, T_INT64, T_UINT32, T_UINT64):
        n = _to_int(fd, v)
        if t in (T_UINT32, T_UINT64) and n < 0:
            raise ProtoError(f"field {fd.name}: negative value for unsigned field")
        return WT_VARINT, _varint(n)
    if t in (T_SINT32, T_SINT64):
        n = _to_int(fd, v)
        return WT_VARINT, _varint((n << 1) ^ (n >> 63) if n < 0 else n << 1)
    if t == T_DOUBLE:
        return WT_I64, struct.pack("<d", _to_float(fd, v))
    if t == T_FLOAT:
        return WT_I32, struct.pack("<f", _to_float(fd, v))
    if t == T_FIXED64:
        return WT_I64, struct.pack("<Q", _to_int(fd, v) & ((1 << 64) - 1))
    if t == T_SFIXED64:
        return WT_I64, struct.pack("<q", _to_int(fd, v))
    if t == T_FIXED32:
        return WT_I32, struct.pack("<I", _to_int(fd, v) & 0xFFFFFFFF)
    if t == T_SFIXED32:
        return WT_I32, struct.pack("<i", _to_int(fd, v))
    if t == T_STRING:
        if isinstance(v, (dict, list)):
            raise ProtoError(f"field {fd.name}: expected string")
        if isinstance(v, bool):
            v = "true" if v else "false"
        b = str(v).encode("utf-8")
        return WT_LEN, _varint(len(b)) + b
    if t == T_BYTES:
        if not isinstance(v, str):
            raise ProtoError(f"field {fd.name}: expected base64 string")
        s = v.strip()
        try:
            s2 = s.replace("-", "+").replace("_", "/")
            b = base64.b64decode(s2 + "=" * (-len(s2) % 4), validate=True)
        except (ValueError, TypeError):
            raise ProtoError(f"field {fd.name}: invalid base64")
        return WT_LEN, _varint(len(b)) + b
    if t == T_MESSAGE:
        if fd.message is None:
            raise ProtoError(f"field {fd.name}: unresolved type {fd.type_name}")
        b = encode_message(fd.message, v)
        return WT_LEN, _varint(len(b)) + b
    raise ProtoError(f"field {fd.name}: unsupported type")


def _encode_field(fd, v, proto3):
    if fd.label == LABEL_REPEATED and fd.message is not None and fd.message.map_entry:
        if not isinstance(v, dict):
            raise ProtoError(f"field {fd.name}: expected object for map")
        kf = fd.message.by_number.get(1)
        vf = fd.message.by_number.get(2)
        out = bytearray()
        for k, val in v.items():
            if kf.type == T_BOOL:
                k = k in (True, "true")
            entry = bytearray()
            wt, raw = _encode_scalar(kf, k)
            entry += _tag(1, wt) + raw
            if val is not None:
                wt, raw = _encode_scalar(vf, val)
                entry += _tag(2, wt) + raw
            out += _tag(fd.number, WT_LEN) + _varint(len(entry)) + entry
        return bytes(out)
    if fd.label == LABEL_REPEATED:
        if not isinstance(v, list):
            v = [v]
        packed = fd.packed if fd.packed is not None else proto3
        if packed and fd.type in PACKABLE:
            body = b"".join(_encode_scalar(fd, x)[1] for x in v if x is not None)
            if not body:
                return b""
            return _tag(fd.number, WT_LEN) + _varint(len(body)) + body
        out = bytearray()
        for x in v:
            if x is None:
                continue
            wt, raw = _encode_scalar(fd, x)
            out += _tag(fd.number, wt) + raw
        return bytes(out)
    wt, raw = _encode_scalar(fd, v)
    return _tag(fd.number, wt) + raw


def encode_message(md, obj):
    if not isinstance(obj, dict):
        raise ProtoError(f"{md.full_name}: expected JSON object")
    parts = []
    for key, v in obj.items():
        fd = md.by_key.get(key)
        if fd is None or v is None:
            continue  # unknown fields are ignored
        parts.append((fd.number, _encode_field(fd, v, md.proto3)))
    parts.sort(key=lambda p: p[0])
    return b"".join(p[1] for p in parts)


# ---------------------------------------------------------------------------
# HPACK
# ---------------------------------------------------------------------------

STATIC_TABLE = [
    (":authority", ""), (":method", "GET"), (":method", "POST"), (":path", "/"),
    (":path", "/index.html"), (":scheme", "http"), (":scheme", "https"), (":status", "200"),
    (":status", "204"), (":status", "206"), (":status", "304"), (":status", "400"),
    (":status", "404"), (":status", "500"), ("accept-charset", ""),
    ("accept-encoding", "gzip, deflate"), ("accept-language", ""), ("accept-ranges", ""),
    ("accept", ""), ("access-control-allow-origin", ""), ("age", ""), ("allow", ""),
    ("authorization", ""), ("cache-control", ""), ("content-disposition", ""),
    ("content-encoding", ""), ("content-language", ""), ("content-length", ""),
    ("content-location", ""), ("content-range", ""), ("content-type", ""), ("cookie", ""),
    ("date", ""), ("etag", ""), ("expect", ""), ("expires", ""), ("from", ""), ("host", ""),
    ("if-match", ""), ("if-modified-since", ""), ("if-none-match", ""), ("if-range", ""),
    ("if-unmodified-since", ""), ("last-modified", ""), ("link", ""), ("location", ""),
    ("max-forwards", ""), ("proxy-authenticate", ""), ("proxy-authorization", ""),
    ("range", ""), ("referer", ""), ("refresh", ""), ("retry-after", ""), ("server", ""),
    ("set-cookie", ""), ("strict-transport-security", ""), ("transfer-encoding", ""),
    ("user-agent", ""), ("vary", ""), ("via", ""), ("www-authenticate", ""),
]

# RFC 7541 Appendix B code lengths; the code is canonical over (length, symbol).
_HUFF_LENGTHS = {
    5: "012aceiost",
    6: " %-./3456789=A_bdfghlmnpru",
    7: ":BCDEFGHIJKLMNOPQRSTUVWYjkqvwxyz",
    8: "&*,;XZ",
    10: "!\"()?",
    11: "'+|",
    12: "#>",
    13: [0] + [ord(c) for c in "$@[]~"],
    14: "^}",
    15: "<`{",
    19: [0x5C, 0xC3, 0xD0],
    20: [0x80, 0x82, 0x83, 0xA2, 0xB8, 0xC2, 0xE0, 0xE2],
    21: [0x99, 0xA1, 0xA7, 0xAC, 0xB0, 0xB1, 0xB3, 0xD1, 0xD8, 0xD9, 0xE3, 0xE5, 0xE6],
    22: [0x81, 0x84, 0x85, 0x86, 0x88, 0x92, 0x9A, 0x9C, 0xA0, 0xA3, 0xA4, 0xA9, 0xAA,
         0xAD, 0xB2, 0xB5, 0xB9, 0xBA, 0xBB, 0xBD, 0xBE, 0xC4, 0xC6, 0xE4, 0xE8, 0xE9],
    23: [0x01, 0x87, 0x89, 0x8A, 0x8B, 0x8C, 0x8D, 0x8F, 0x93, 0x95, 0x96, 0x97, 0x98,
         0x9B, 0x9D, 0x9E, 0xA5, 0xA6, 0xA8, 0xAE, 0xAF, 0xB4, 0xB6, 0xB7, 0xBC, 0xBF,
         0xC5, 0xE7, 0xEF],
    24: [0x09, 0x8E, 0x90, 0x91, 0x94, 0x9F, 0xAB, 0xCE, 0xD7, 0xE1, 0xEC, 0xED],
    25: [0xC7, 0xCF, 0xEA, 0xEB],
    26: [0xC0, 0xC1, 0xC8, 0xC9, 0xCA, 0xCD, 0xD2, 0xD5, 0xDA, 0xDB, 0xEE, 0xF0, 0xF2,
         0xF3, 0xFF],
    27: [0xCB, 0xCC, 0xD3, 0xD4, 0xD6, 0xDD, 0xDE, 0xDF, 0xF1, 0xF4, 0xF5, 0xF6, 0xF7,
         0xF8, 0xFA, 0xFB, 0xFC, 0xFD, 0xFE],
    28: list(range(0x02, 0x09)) + [0x0B, 0x0C] + list(range(0x0E, 0x16))
    + list(range(0x17, 0x20)) + [0x7F, 0xDC, 0xF9],
    30: [0x0A, 0x0D, 0x16, 256],
}


def _build_huffman():
    syms = []
    for ln, group in _HUFF_LENGTHS.items():
        for s in group:
            syms.append((ln, ord(s) if isinstance(s, str) else s))
    syms.sort()
    table = {}
    code = 0
    prev = 0
    for ln, sym in syms:
        code <<= ln - prev
        prev = ln
        table[(ln, code)] = sym
        code += 1
    return table


_HUFF = _build_huffman()


def huffman_decode(data):
    out = bytearray()
    cur = 0
    ln = 0
    for byte in data:
        for bit in range(7, -1, -1):
            cur = (cur << 1) | ((byte >> bit) & 1)
            ln += 1
            sym = _HUFF.get((ln, cur))
            if sym is not None:
                if sym == 256:
                    raise ValueError("EOS in huffman string")
                out.append(sym)
                cur = 0
                ln = 0
            elif ln > 30:
                raise ValueError("invalid huffman code")
    if ln > 7 or cur != (1 << ln) - 1:
        raise ValueError("invalid huffman padding")
    return bytes(out)


class HpackDecoder:
    def __init__(self, max_size=4096):
        self.dynamic = []
        self.size = 0
        self.max_size = max_size
        self.limit = max_size

    def _evict(self):
        while self.dynamic and self.size > self.max_size:
            n, v = self.dynamic.pop()
            self.size -= len(n) + len(v) + 32

    def _get(self, idx):
        if idx <= 0:
            raise ValueError("invalid hpack index 0")
        if idx <= len(STATIC_TABLE):
            return STATIC_TABLE[idx - 1]
        idx -= len(STATIC_TABLE) + 1
        if idx >= len(self.dynamic):
            raise ValueError("hpack index out of range")
        return self.dynamic[idx]

    def decode(self, data):
        pos = 0
        headers = []
        n = len(data)

        def read_int(prefix):
            nonlocal pos
            maxp = (1 << prefix) - 1
            v = data[pos] & maxp
            pos += 1
            if v < maxp:
                return v
            m = 0
            while True:
                if pos >= n:
                    raise ValueError("truncated hpack integer")
                b = data[pos]
                pos += 1
                v += (b & 0x7F) << m
                m += 7
                if not b & 0x80:
                    return v

        def read_str():
            nonlocal pos
            if pos >= n:
                raise ValueError("truncated hpack string")
            huff = data[pos] & 0x80
            ln = read_int(7)
            if pos + ln > n:
                raise ValueError("truncated hpack string")
            raw = bytes(data[pos:pos + ln])
            pos += ln
            if huff:
                raw = huffman_decode(raw)
            return raw.decode("utf-8", errors="replace")

        while pos < n:
            b = data[pos]
            if b & 0x80:
                headers.append(self._get(read_int(7)))
            elif b & 0x40:
                idx = read_int(6)
                name = self._get(idx)[0] if idx else read_str()
                value = read_str()
                headers.append((name, value))
                self.dynamic.insert(0, (name, value))
                self.size += len(name) + len(value) + 32
                self._evict()
            elif b & 0x20:
                size = read_int(5)
                if size > self.limit:
                    raise ValueError("hpack table size update too large")
                self.max_size = size
                self._evict()
            else:
                idx = read_int(4)
                name = self._get(idx)[0] if idx else read_str()
                value = read_str()
                headers.append((name, value))
        return headers


def _hpack_int(value, prefix, flags=0):
    maxp = (1 << prefix) - 1
    if value < maxp:
        return bytes([flags | value])
    out = bytearray([flags | maxp])
    value -= maxp
    while value >= 128:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def hpack_encode(headers):
    """Literal header fields without indexing (no Huffman): stateless and always valid."""
    out = bytearray()
    for name, value in headers:
        nb = str(name).lower().encode("utf-8")
        vb = str(value).encode("utf-8")
        out += b"\x00" + _hpack_int(len(nb), 7) + nb + _hpack_int(len(vb), 7) + vb
    return bytes(out)


# ---------------------------------------------------------------------------
# HTTP/2 server
# ---------------------------------------------------------------------------

F_DATA, F_HEADERS, F_PRIORITY, F_RST, F_SETTINGS, F_PUSH, F_PING, F_GOAWAY, F_WINDOW, \
    F_CONT = range(10)
FL_END_STREAM = 0x1
FL_ACK = 0x1
FL_END_HEADERS = 0x4
FL_PADDED = 0x8
FL_PRIORITY = 0x20
PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"
DEFAULT_WINDOW = 65535

GRPC_UNIMPLEMENTED = 12
GRPC_INTERNAL = 13
GRPC_INVALID_ARGUMENT = 3


class GrpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _frame(ftype, flags, stream, payload=b""):
    return struct.pack(">I", len(payload))[1:] + bytes([ftype, flags]) + \
        struct.pack(">I", stream & 0x7FFFFFFF) + payload


class _Stream:
    def __init__(self, sid, window):
        self.id = sid
        self.headers = []
        self.body = bytearray()
        self.window = window
        self.closed = False
        self.dispatched = False


class H2Connection:
    def __init__(self, sock, handler, log=None):
        self.sock = sock
        self.handler = handler
        self.log = log
        self.wlock = threading.Lock()
        self.cond = threading.Condition()
        self.decoder = HpackDecoder()
        self.streams = {}
        self.conn_window = DEFAULT_WINDOW
        self.peer_initial_window = DEFAULT_WINDOW
        self.peer_max_frame = 16384
        self.closed = False

    # -- io --------------------------------------------------------------------

    def _recv_exact(self, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("connection closed")
            buf += chunk
        return bytes(buf)

    def _send(self, data):
        with self.wlock:
            self.sock.sendall(data)

    def _send_headers(self, sid, headers, end_stream):
        block = hpack_encode(headers)
        maxf = self.peer_max_frame
        first, rest = block[:maxf], block[maxf:]
        flags = (FL_END_STREAM if end_stream else 0)
        frames = []
        if not rest:
            frames.append(_frame(F_HEADERS, flags | FL_END_HEADERS, sid, first))
        else:
            frames.append(_frame(F_HEADERS, flags, sid, first))
            while rest:
                chunk, rest = rest[:maxf], rest[maxf:]
                frames.append(_frame(F_CONT, 0 if rest else FL_END_HEADERS, sid, chunk))
        self._send(b"".join(frames))

    def _send_data(self, st, data, end_stream):
        pos = 0
        if not data:
            self._send(_frame(F_DATA, FL_END_STREAM if end_stream else 0, st.id))
            return
        while pos < len(data):
            with self.cond:
                while (self.conn_window <= 0 or st.window <= 0) and not (self.closed or st.closed):
                    self.cond.wait(1.0)
                if self.closed or st.closed:
                    raise ConnectionError("stream closed")
                n = min(len(data) - pos, self.conn_window, st.window, self.peer_max_frame)
                self.conn_window -= n
                st.window -= n
            chunk = data[pos:pos + n]
            pos += n
            last = pos >= len(data)
            self._send(_frame(F_DATA, FL_END_STREAM if (last and end_stream) else 0, st.id,
                              chunk))

    # -- main loop -------------------------------------------------------------

    def serve(self):
        try:
            if self._recv_exact(len(PREFACE)) != PREFACE:
                return
            # SETTINGS_MAX_CONCURRENT_STREAMS=1000, SETTINGS_ENABLE_PUSH=0
            self._send(_frame(F_SETTINGS, 0, 0, struct.pack(">HI", 3, 1000)
                              + struct.pack(">HI", 2, 0)))
            pending = None  # (stream id, flags, bytearray) while awaiting CONTINUATION
            while True:
                head = self._recv_exact(9)
                ln = struct.unpack(">I", b"\x00" + head[:3])[0]
                ftype, flags = head[3], head[4]
                sid = struct.unpack(">I", head[5:9])[0] & 0x7FFFFFFF
                payload = self._recv_exact(ln) if ln else b""
                if pending is not None and ftype != F_CONT:
                    self._goaway(1)
                    return
                if ftype == F_SETTINGS:
                    if not flags & FL_ACK:
                        self._apply_settings(payload)
                        self._send(_frame(F_SETTINGS, FL_ACK, 0))
                elif ftype == F_PING:
                    if not flags & FL_ACK:
                        self._send(_frame(F_PING, FL_ACK, 0, payload))
                elif ftype == F_GOAWAY:
                    return
                elif ftype == F_WINDOW:
                    inc = struct.unpack(">I", payload[:4])[0] & 0x7FFFFFFF if ln >= 4 else 0
                    with self.cond:
                        if sid == 0:
                            self.conn_window += inc
                        elif sid in self.streams:
                            self.streams[sid].window += inc
                        self.cond.notify_all()
                elif ftype == F_RST:
                    with self.cond:
                        st = self.streams.pop(sid, None)
                        if st is not None:
                            st.closed = True
                        self.cond.notify_all()
                elif ftype == F_HEADERS:
                    p = payload
                    pad = 0
                    if flags & FL_PADDED:
                        pad = p[0]
                        p = p[1:]
                    if flags & FL_PRIORITY:
                        p = p[5:]
                    if pad:
                        p = p[:len(p) - pad]
                    pending = (sid, flags, bytearray(p))
                    if flags & FL_END_HEADERS:
                        self._on_headers(*pending)
                        pending = None
                elif ftype == F_CONT:
                    if pending is None or pending[0] != sid:
                        self._goaway(1)
                        return
                    pending[2].extend(payload)
                    if flags & FL_END_HEADERS:
                        self._on_headers(*pending)
                        pending = None
                elif ftype == F_DATA:
                    p = payload
                    if flags & FL_PADDED and p:
                        pad = p[0]
                        p = p[1:len(p) - pad]
                    st = self.streams.get(sid)
                    if ln:
                        upd = struct.pack(">I", ln)
                        out = _frame(F_WINDOW, 0, 0, upd)
                        if st is not None and not flags & FL_END_STREAM:
                            out += _frame(F_WINDOW, 0, sid, upd)
                        self._send(out)
                    if st is not None and not st.dispatched:
                        st.body.extend(p)
                        if flags & FL_END_STREAM:
                            self._dispatch(st)
                # PRIORITY, PUSH_PROMISE and unknown frames are ignored
        except (ConnectionError, OSError, ValueError, IndexError, struct.error):
            pass
        finally:
            with self.cond:
                self.closed = True
                self.cond.notify_all()
            try:
                self.sock.close()
            except OSError:
                pass

    def _goaway(self, code):
        try:
            self._send(_frame(F_GOAWAY, 0, 0, struct.pack(">II", 0, code)))
        except OSError:
            pass

    def _apply_settings(self, payload):
        for i in range(0, len(payload) - len(payload) % 6, 6):
            ident, val = struct.unpack(">HI", payload[i:i + 6])
            if ident == 4:  # INITIAL_WINDOW_SIZE
                with self.cond:
                    delta = val - self.peer_initial_window
                    self.peer_initial_window = val
                    for st in self.streams.values():
                        st.window += delta
                    self.cond.notify_all()
            elif ident == 5:  # MAX_FRAME_SIZE
                self.peer_max_frame = max(16384, min(val, (1 << 24) - 1))
            elif ident == 1:  # HEADER_TABLE_SIZE (for our encoder; we never index)
                pass

    def _on_headers(self, sid, flags, block):
        headers = self.decoder.decode(bytes(block))
        st = self.streams.get(sid)
        if st is None:
            st = _Stream(sid, self.peer_initial_window)
            st.headers = headers
            with self.cond:
                self.streams[sid] = st
        # else: request trailers; ignored
        if flags & FL_END_STREAM and not st.dispatched:
            self._dispatch(st)

    def _dispatch(self, st):
        st.dispatched = True
        threading.Thread(target=self._serve_stream, args=(st,), daemon=True).start()

    def _serve_stream(self, st):
        hdrs = st.headers
        get = {}
        for k, v in hdrs:
            get.setdefault(k.lower(), v)
        base = [(":status", "200"), ("content-type", "application/grpc")]
        try:
            try:
                path = get.get(":path", "")
                if get.get(":method", "POST") != "POST":
                    raise GrpcError(GRPC_UNIMPLEMENTED, "method must be POST")
                parts = path.split("?", 1)[0].lstrip("/").split("/")
                if len(parts) != 2 or not parts[0] or not parts[1]:
                    raise GrpcError(GRPC_UNIMPLEMENTED, f"malformed path {path!r}")
                body = bytes(st.body)
                if len(body) == 0:
                    msg = b""
                else:
                    if len(body) < 5:
                        raise GrpcError(GRPC_INTERNAL, "truncated gRPC message frame")
                    compressed = body[0]
                    mlen = struct.unpack(">I", body[1:5])[0]
                    if len(body) < 5 + mlen:
                        raise GrpcError(GRPC_INTERNAL, "truncated gRPC message")
                    if compressed:
                        raise GrpcError(GRPC_UNIMPLEMENTED, "compressed messages not supported")
                    msg = body[5:5 + mlen]
                metadata, reply = self.handler(parts[0], parts[1], hdrs, msg)
            except GrpcError as e:
                self._send_headers(st.id, base + [
                    ("grpc-status", str(e.code)),
                    ("grpc-message", urllib.parse.quote(e.message, safe=" !\"#$&'()*+,-./:;<=>?@[\\]^_`{|}~")),
                ], end_stream=True)
                return
            except Exception as e:  # noqa: BLE001
                if self.log:
                    self.log.error("grpc handler failed", error=str(e))
                self._send_headers(st.id, base + [("grpc-status", str(GRPC_INTERNAL)),
                                                  ("grpc-message", "internal error")],
                                   end_stream=True)
                return
            reserved = {":status", "content-type", "grpc-status", "grpc-message"}
            extra = [(k.lower(), v) for k, v in metadata if k.lower() not in reserved]
            self._send_headers(st.id, base + extra, end_stream=False)
            framed = b"\x00" + struct.pack(">I", len(reply)) + reply
            self._send_data(st, framed, end_stream=False)
            self._send_headers(st.id, [("grpc-status", "0"), ("grpc-message", "OK")],
                               end_stream=True)
        except (OSError, ConnectionError):
            pass
        finally:
            with self.cond:
                self.streams.pop(st.id, None)


class GrpcServer:
    """handler(service, method, headers, message_bytes) -> (metadata list, reply bytes);
    raise GrpcError for gRPC errors."""

    def __init__(self, host, port, handler, log=None):
        self.handler = handler
        self.log = log
        infos = socket.getaddrinfo(host or None, port, socket.AF_UNSPEC, socket.SOCK_STREAM,
                                   0, socket.AI_PASSIVE)
        family, _, _, _, addr = infos[0]
        self.sock = socket.socket(family, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(addr)
        self.sock.listen(128)

    def serve_forever(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            threading.Thread(target=H2Connection(conn, self.handler, self.log).serve,
                             daemon=True).start()

    def start(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
