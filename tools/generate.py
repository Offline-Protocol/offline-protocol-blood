#!/usr/bin/env python3
"""Writes the typed part of the bindings from the SDK's interface definition.

    python3 tools/generate.py                 regenerate from tools/offline_protocol.udl
    python3 tools/generate.py --sdk ../offline-protocol-sdk
                                              copy the definition from an SDK checkout first
    python3 tools/generate.py --check         fail if the committed files are stale

Everything in src/generated, and tests/generated_tests.blood, is written here and nowhere else.
A type the generator has no rule for is an error, never a guess.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UDL = ROOT / "tools/offline_protocol.udl"
UDL_IN_SDK = "crates/offline-protocol-uniffi/src/offline_protocol.udl"
OUT = ROOT / "src/generated"
TESTS = ROOT / "tests/generated_tests.blood"

# Written by hand in src/, because they build an object or take a callback.
HAND_WRITTEN = {
    "OfflineProtocol": {
        "constructor", "poll_event", "set_event_callback", "initialize_mls",
        "set_ble_transport_callback", "set_wifi_direct_transport_callback",
        "set_reticulum_transport_callback", "set_nostr_transport_callback",
    },
    "namespace": {"run_storage_conformance"},
    "MeshServices": {"constructor"},
    "DataStore": {"constructor", "with_storage"},
}

# The library fills this in and refuses a configuration that has it (docs/bridges/c.md, K3).
OMITTED_FIELDS = {("TelemetryConfig", "os")}
OMITTED_ENUMS = {"TelemetryOs"}


@dataclass
class Object:
    wire: str        # prefix of the method's name on the wire
    owner: str       # prefix of the function's name in Blood
    file: str
    about: str


OBJECTS = {
    "OfflineProtocol": Object("", "Engine.", "engine_methods.blood", "The engine's methods."),
    "MeshServices": Object("services.", "Services.", "services.blood",
                           "Services on the mesh: `offline_protocol.Services.discover_services(engine)`."),
    "DataStore": Object("data.", "Data.", "data.blood",
                        "Replicated documents: `offline_protocol.Data.map_set(engine, ..)`."),
    "namespace": Object("", "", "functions.blood", "Functions that need no engine."),
}

SCALARS = {
    "string": "str", "boolean": "bool", "u8": "u8", "u16": "u16", "u32": "u32", "u64": "u64",
    "i16": "i16", "i32": "i32", "i64": "i64", "f32": "f32", "float": "f32", "double": "f64",
}
BYTES = {"bytes", "sequence<u8>"}
KEYWORDS = {
    "as", "break", "bundle", "catch", "const", "continue", "defer", "else", "enum", "extern",
    "fail", "fails", "false", "fn", "for", "if", "impl", "in", "is", "layer", "let", "linear",
    "loop", "match", "move", "mut", "namespace", "needs", "priv", "provide", "pub", "recur",
    "region", "return", "scope", "service", "struct", "test", "trait", "true", "try", "type",
    "view", "where", "while",
}


@dataclass
class Field:
    name: str
    type: str
    default: str | None = None
    docs: list[str] = field(default_factory=list)


@dataclass
class Method:
    name: str
    params: list[Field]
    ret: str
    docs: list[str]


@dataclass
class Definition:
    enums: dict[str, tuple[list[str], list[str]]]
    records: dict[str, tuple[list[Field], list[str]]]
    objects: dict[str, list[Method]]


# --- reading the definition -------------------------------------------------------------------

def statements(lines: list[str]) -> list[tuple[str, list[str]]]:
    """Splits a block's lines at `;`, each statement with the comment directly above it."""
    out: list[tuple[str, list[str]]] = []
    docs: list[str] = []
    code = ""
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("//"):
            text = stripped[2:].removeprefix(" ").rstrip()
            if not code:
                docs = [] if set(text) == {"="} else docs + [text]
            continue
        if not stripped:
            if not code:
                docs = []
            continue
        code += " " + stripped.split(" //", 1)[0]
        while ";" in code:
            head, code = code.split(";", 1)
            code = code.strip()
            if head.strip():
                out.append((head.strip(), docs))
            docs = []
    if code.strip():
        raise ValueError(f"unfinished statement: {code.strip()!r}")
    return out


def compact(udl_type: str) -> str:
    return re.sub(r"\s+", "", udl_type)


def split_params(text: str) -> list[str]:
    out, depth, current = [], 0, ""
    for ch in text:
        depth += (ch == "<") - (ch == ">")
        if ch == "," and depth == 0:
            out.append(current)
            current = ""
        else:
            current += ch
    return [p.strip() for p in [*out, current] if p.strip()]


def read_field(text: str, docs: list[str]) -> Field:
    head, eq, default = text.partition("=")
    udl_type, _, name = head.strip().rpartition(" ")
    if not udl_type:
        raise ValueError(f"cannot read {text!r}")
    return Field(name, compact(udl_type), default.strip() if eq else None, docs)


def read_method(text: str, docs: list[str]) -> Method:
    attrs = ""
    if text.startswith("["):
        attrs, text = text[1:].split("]", 1)
    head, _, rest = text.strip().partition("(")
    params = [read_field(p, []) for p in split_params(rest.rsplit(")", 1)[0])]
    if head.strip() == "constructor":
        named = re.search(r"Name\s*=\s*(\w+)", attrs)
        return Method(named.group(1) if named else "constructor", params, "object", docs)
    ret, _, name = head.strip().rpartition(" ")
    return Method(name, params, compact(ret), docs)


OPEN = re.compile(r"^(namespace|dictionary|enum|interface|callback interface)\s+(\w+)\s*\{$")


def read_definition(text: str) -> Definition:
    enums, records, objects = {}, {}, {}
    lines = text.splitlines()
    docs: list[str] = []
    at = 0
    while at < len(lines):
        stripped = lines[at].strip()
        opened = OPEN.match(stripped)
        if not opened:
            if stripped.startswith("//"):
                comment = stripped[2:].removeprefix(" ").rstrip()
                docs = [] if set(comment) == {"="} else docs + [comment]
            elif not stripped.startswith("["):
                if stripped:
                    raise ValueError(f"line {at + 1}: cannot read {stripped!r}")
                docs = []
            at += 1
            continue
        end = next(i for i in range(at + 1, len(lines)) if lines[i].rstrip() == "};")
        kind, name, body = opened.group(1), opened.group(2), lines[at + 1:end]
        if kind == "enum":
            code = "\n".join(line.split("//", 1)[0] for line in body)
            enums[name] = (re.findall(r'"(\w+)"', code), docs)
        elif kind == "dictionary":
            records[name] = ([read_field(s, d) for s, d in statements(body)], docs)
        elif kind != "callback interface":
            key = "namespace" if kind == "namespace" else name
            objects[key] = [read_method(s, d) for s, d in statements(body)]
        docs = []
        at = end + 1
    if set(objects) != set(OBJECTS):
        raise ValueError(f"the definition's objects are {sorted(objects)}, not {sorted(OBJECTS)}")
    return Definition(enums, records, objects)


# --- writing Blood ----------------------------------------------------------------------------

class Writer:
    def __init__(self, definition: Definition, digest: str):
        self.d = definition
        self.digest = digest

    def ident(self, name: str) -> str:
        return f"r#{name}" if name in KEYWORDS else name

    def docs(self, lines: list[str], indent: str = "") -> str:
        while lines and not lines[-1]:
            lines = lines[:-1]
        return "".join(f"{indent}/// {line}".rstrip() + "\n" for line in lines)

    def header(self, about: str) -> str:
        return (f"/// {about}\n///\n"
                "/// Generated by tools/generate.py from the SDK's interface definition. Do not edit.\n"
                f"/// Definition: sha256 {self.digest}\n"
                "namespace offline_protocol\n\n")

    def value(self, udl: str) -> str:
        """A type as a record field or a result."""
        if udl.endswith("?"):
            return f"Option<{self.value(udl[:-1])}>"
        if udl in BYTES:
            return "Blob"
        if udl in SCALARS:
            return SCALARS[udl]
        if udl == "record<DOMString,string>":
            return "Map<str, str>"
        if udl.startswith("sequence<"):
            return f"Vec<{self.value(udl[9:-1])}>"
        if udl in self.d.records or (udl in self.d.enums and udl not in OMITTED_ENUMS):
            return udl
        raise ValueError(f"no rule for the type {udl!r}")

    def param(self, udl: str) -> str:
        """A type as a parameter: bytes are lent, not wrapped."""
        if udl in BYTES:
            return "[u8]"
        if udl.endswith("?") and udl[:-1] in BYTES:
            return "Option<[u8]>"
        return self.value(udl)

    def has_float(self, udl: str) -> bool:
        base = udl.rstrip("?")
        if base.startswith("sequence<") and base not in BYTES:
            return self.has_float(base[9:-1])
        if base in self.d.records:
            return any(self.has_float(f.type) for f in self.d.records[base][0])
        return base in {"f32", "float", "double"}

    def fields(self, record: str) -> list[Field]:
        return [f for f in self.d.records[record][0] if (record, f.name) not in OMITTED_FIELDS]

    def types(self) -> str:
        out = [self.header("The definition's records and enums.")]
        for name, (variants, docs) in self.d.enums.items():
            if name in OMITTED_ENUMS or name in ("ProtocolError", "MlsStorageError"):
                continue
            out.append(f"{self.docs(docs)}@derive(Copy, Eq, Show, std.Json)\npub enum {name} {{\n"
                       + "".join(f"    {v},\n" for v in variants) + "}\n\n")
        for name, (_fields, docs) in self.d.records.items():
            derives = "std.Json" if self.has_float(name) else "Eq, std.Json"
            out.append(f"{self.docs(docs)}@derive({derives})\npub struct {name} {{\n")
            for f in self.fields(name):
                out.append(self.docs(f.docs, "    "))
                ident = self.ident(f.name)
                if f.type.endswith("?") or f.default is not None:
                    # Left out while unset, so the engine applies the definition's default and
                    # these bindings never carry a second copy of it.
                    inner = self.value(f.type.removesuffix("?"))
                    if f.default not in (None, "null"):
                        out.append(f"    /// The engine's default is `{f.default}`.\n")
                    out.append("    @std.Json(omit_empty)\n"
                               f"    pub {ident}: Option<{inner}> = .None,\n")
                else:
                    out.append(f"    pub {ident}: {self.value(f.type)},\n")
            out.append("}\n\n")
        return "".join(out).rstrip("\n") + "\n"

    def errors(self) -> str:
        variants, _docs = self.d.enums["ProtocolError"]
        listed = "".join(f"    {v},\n" for v in variants)
        arms = "".join(f'        "{v}" => .{v},\n' for v in variants)
        names = "".join(f'        .{v} => "{v}",\n' for v in [*variants, "Unknown"])
        return (self.header("The reasons the engine gives for refusing.")
                + "/// The definition's `ProtocolError`, in its order.\n"
                + "@derive(Copy, Eq, Show)\npub enum ErrorKind {\n" + listed
                + "    /// A reason these bindings don't know: the library is newer.\n    Unknown,\n}\n\n"
                + "priv fn error_kind_of(name: str) -> ErrorKind {\n    match name {\n" + arms
                + "        _ => .Unknown,\n    }\n}\n\n"
                + "/// The definition's name for it, such as `MlsNotInitialized`.\n"
                + "pub fn ErrorKind.name(kind: ErrorKind) -> str {\n    match kind {\n" + names + "    }\n}\n")

    def method(self, obj: Object, m: Method) -> str:
        wire = obj.wire + m.name
        static = obj is OBJECTS["namespace"]
        # Trailing optional parameters may be left out of a call.
        first_default = len(m.params)
        while first_default and m.params[first_default - 1].type.endswith("?"):
            first_default -= 1
        signature = [] if static else ["engine: Engine"]
        for i, p in enumerate(m.params):
            signature.append(f"{self.ident(p.name)}: {self.param(p.type)}"
                             + (" = .None" if i >= first_default else ""))
        ret = m.ret
        optional_bytes = ret.endswith("?") and ret[:-1] in BYTES
        blood_ret = {True: "Option<Vec<u8>>"}.get(optional_bytes) or (
            "Vec<u8>" if ret in BYTES else "" if ret == "void" else self.value(ret))
        arrow = f" -> {blood_ret}" if blood_ret else ""

        body = []
        call = "call_static" if static else "engine.call"
        if m.params:
            body.append("let args = new_params()")
            for p in m.params:
                put = ("put_bytes" if p.type in BYTES
                       else "put_optional_bytes" if p.type.endswith("?") and p.type[:-1] in BYTES
                       else "put_text" if p.type == "string" else "put")
                body.append(f'{put}(mut args, "{p.name}", {self.ident(p.name)})')
            invoke = f'{call}("{wire}", finish_params(move args))?'
        else:
            invoke = f'{call}("{wire}")?'
        if ret == "void":
            body.append(f"let _ = {invoke}")
        elif ret in BYTES:
            body.append(f'let blob: Blob = decode_result("{wire}", {invoke})?')
            body.append("Blob.into_vec(move blob)")
        elif optional_bytes:
            body.append(f'let blob: Option<Blob> = decode_result("{wire}", {invoke})?')
            body.append("match move blob { .Some(b) => .Some(Blob.into_vec(move b)), .None => .None }")
        else:
            body.append(f'decode_result("{wire}", {invoke})?')
        return (self.docs(m.docs)
                + f"pub fn {obj.owner}{self.ident(m.name)}({', '.join(signature)}){arrow}"
                + " needs { Native } fails { Error } {\n"
                + "".join(f"    {line}\n" for line in body) + "}\n")

    def methods(self, key: str) -> str:
        obj = OBJECTS[key]
        listed = {m.name for m in self.d.objects[key]}
        if missing := HAND_WRITTEN[key] - listed:
            raise ValueError(f"{key} no longer declares {sorted(missing)}: update HAND_WRITTEN")
        wanted = [m for m in self.d.objects[key] if m.name not in HAND_WRITTEN[key]]
        return self.header(obj.about) + "\n".join(self.method(obj, m) for m in wanted)

    # --- the contract test --------------------------------------------------------------------

    def sample(self, udl: str, as_param: bool) -> str:
        if udl.endswith("?"):
            return f".Some({self.sample(udl[:-1], as_param)})"
        if udl in BYTES:
            return "bytes" if as_param else "Blob { bytes: [1, 2, 3] }"
        if udl == "string":
            return '"x"'
        if udl == "boolean":
            return "true"
        if udl in ("f32", "float", "double"):
            return "0.5"
        if udl in SCALARS:
            return "1"
        if udl == "record<DOMString,string>":
            return "Map.new()"
        if udl.startswith("sequence<"):
            return f"[{self.sample(udl[9:-1], False)}]"
        if udl in self.d.enums:
            return f"{udl}.{self.d.enums[udl][0][0]}"
        inner = ", ".join(f"{self.ident(f.name)}: "
                          + (f".Some({self.sample(f.type.removesuffix('?'), False)})"
                             if f.type.endswith("?") or f.default is not None
                             else self.sample(f.type, False))
                          for f in self.fields(udl))
        return f"{udl} {{ {inner} }}"

    def tests(self) -> str:
        out = [self.header("Calls every generated function against the real library."),
               textwrap.dedent('''\
               // The engine may answer or refuse: the arguments are made up. What must never happen is
               // that it doesn't know the method, can't read the parameters, or gives a result these
               // bindings can't read. `expect_answer` in support_tests.blood checks that.

               ''')]
        last = {"stop", "pause", "close_file_stores", "close_stores", "wipe_all"}
        for key, obj in OBJECTS.items():
            wanted = [m for m in self.d.objects[key] if m.name not in HAND_WRITTEN[key]]
            wanted.sort(key=lambda m: m.name in last)  # stable: these go at the end
            chunks = [wanted[i:i + 35] for i in range(0, len(wanted), 35)]
            for number, chunk in enumerate(chunks, 1):
                out.append(f'test "contract: {key} {number}" {{\n    provide {{ Native, std.sys.Host }} {{\n'
                           "        let bytes: Vec<u8> = [1, 2, 3]\n"
                           "        let dir = std.r#test.TempDir.with_prefix(\"offline-protocol\")?\n"
                           "        defer std.r#test.TempDir.close_quiet(move dir)\n"
                           "        let engine = open_started(dir.path(), \"contract\")?\n"
                           "        defer engine.close()\n        assert bytes.len() == 3\n")
                for m in chunk:
                    args = [] if key == "namespace" else ["engine"]
                    args += [self.sample(p.type, True) for p in m.params]
                    out.append(f'        expect_answer("{obj.wire}{m.name}", '
                               f"try {obj.owner}{self.ident(m.name)}({', '.join(args)}))\n")
                out.append("    }\n}\n\n")
        return "".join(out).rstrip("\n") + "\n"

    def files(self) -> dict[Path, str]:
        out = {OUT / "types.blood": self.types(), OUT / "error_kind.blood": self.errors(),
               TESTS: self.tests()}
        for key, obj in OBJECTS.items():
            out[OUT / obj.file] = self.methods(key)
        return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sdk", type=Path, help="an SDK checkout to copy the definition from")
    parser.add_argument("--check", action="store_true", help="change nothing; fail if anything is stale")
    args = parser.parse_args()

    if args.sdk:
        source = args.sdk / UDL_IN_SDK
        if args.check:
            if source.read_bytes() != UDL.read_bytes():
                print(f"stale: {UDL.relative_to(ROOT)} differs from {source}")
                return 1
        else:
            shutil.copyfile(source, UDL)

    raw = UDL.read_bytes()
    files = Writer(read_definition(raw.decode()), hashlib.sha256(raw).hexdigest()).files()
    stale = [p for p, text in files.items() if not p.exists() or p.read_text() != text]
    stale += [p for p in OUT.glob("*.blood") if p not in files]
    if args.check:
        for path in stale:
            print(f"stale: {path.relative_to(ROOT)}")
        return 1 if stale else 0
    OUT.mkdir(parents=True, exist_ok=True)
    for path, text in files.items():
        path.write_text(text)
    for path in OUT.glob("*.blood"):
        if path not in files:
            path.unlink()
    print(f"wrote {len(files)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
