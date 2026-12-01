"""Retained Mach-O section/UUID proof, strengthened for file-backed TLS on both native architectures."""
import hashlib,struct

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def sections(data):
    require(data[:4] == b'\xcf\xfa\xed\xfe', 'Expected thin little-endian Mach-O64')
    ncommands, command_bytes = struct.unpack_from('<II', data, 16)
    at = 32
    result = {}
    for _ in range(ncommands):
        command, size = struct.unpack_from('<II', data, at)
        require(size >= 8 and at+size <= 32+command_bytes <= len(data), 'Invalid load command extent')
        if command == 0x19:
            require(size >= 72, 'Truncated segment command')
            count = struct.unpack_from('<I', data, at+64)[0]
            require(72+80*count <= size, 'Truncated section table')
            for index in range(count):
                entry = at+72+80*index
                name = data[entry:entry+16].rstrip(b'\0').decode('ascii')
                segment = data[entry+16:entry+32].rstrip(b'\0').decode('ascii')
                length = struct.unpack_from('<Q', data, entry+40)[0]
                offset = struct.unpack_from('<I', data, entry+48)[0]
                flags = struct.unpack_from('<I', data, entry+64)[0]
                if segment in ('__DWARF', '__LINKEDIT') or (flags & 0xff) in (1, 0x0c, 0x12) or flags & 0x02000000:
                    continue
                require(offset+length <= len(data), 'Section exceeds file')
                key = f'{segment},{name}'
                require(key not in result, f'Duplicate section: {key}')
                result[key] = {'vm_address': struct.unpack_from('<Q', data, entry+32)[0], 'bytes': length, 'sha256': hashlib.sha256(data[offset:offset+length]).hexdigest()}
        at += size
    require(at == 32+command_bytes and '__TEXT,__text' in result, 'Missing executable text section')
    return result

def uuid(data):
    count = struct.unpack_from('<I', data, 16)[0]
    at = 32
    observed = []
    for _ in range(count):
        command, size = struct.unpack_from('<II', data, at)
        if command == 0x1b:
            require(size == 24, 'Invalid UUID command')
            observed.append(data[at+8:at+24].hex())
        at += size
    require(len(observed) == 1, 'Expected one linked UUID')
    return observed[0]

def zero_layout(data):
    # sections() validates load-command and table bounds first.
    sections(data)
    count=struct.unpack_from("<I",data,16)[0];at=32;result={}
    for _ in range(count):
        command,size=struct.unpack_from("<II",data,at)
        if command==0x19:
            for index in range(struct.unpack_from("<I",data,at+64)[0]):
                entry=at+72+80*index;name=data[entry:entry+16].rstrip(b"\0").decode();segment=data[entry+16:entry+32].rstrip(b"\0").decode();flags=struct.unpack_from("<I",data,entry+64)[0]
                if segment in ("__DWARF","__LINKEDIT") or flags&0x02000000 or flags&0xff not in (1,0x0c,0x12):continue
                key=segment+","+name;require(key not in result,"Duplicate zero-fill layout")
                address,length=struct.unpack_from("<QQ",data,entry+32);require(address+length<=2**64,"Zero-fill VM extent overflow")
                result[key]={"vm_address":address,"bytes":length,"type":flags&0xff}
        at+=size
    return result

def identity(data,arch):
    require(arch in ("x86_64","arm64"),"Unsupported native Mach-O target")
    require(len(data)>=32 and data[:4]==b"\xcf\xfa\xed\xfe","Expected thin Mach-O64")
    require(struct.unpack_from("<I",data,4)[0]=={"x86_64":0x01000007,"arm64":0x0100000c}[arch],"Mach-O architecture differs")
    runtime=sections(data)
    return {"uuid":uuid(data),"runtime_sections":runtime,"zero_fill_layout":zero_layout(data)}

def compare(compiled,stages,shipping,arch):
    expected=identity(compiled,arch)
    for name,data in {**stages,"shipping":shipping}.items():require(identity(data,arch)==expected,"Mach-O runtime bytes/VM layout/UUID differ: "+name)
    return {"status":"passed","compiled_sha256":hashlib.sha256(compiled).hexdigest(),"stage_sha256":{k:hashlib.sha256(v).hexdigest() for k,v in stages.items()},"shipping_sha256":hashlib.sha256(shipping).hexdigest(),**expected,"excluded":"DWARF/debug, LINKEDIT symbols/signatures and genuine zero-fill file bytes; zero-fill VM layout remains exact. File-backed TLS type0x11 is included."}
