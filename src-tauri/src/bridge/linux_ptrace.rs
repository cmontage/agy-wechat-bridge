use std::fs::{self, File};
use std::io::Read;
use std::path::Path;

const WCDB_CIPHER_MARKER: &[u8] = b"com.Tencent.WCDB.Config.Cipher\0";
const V1_IMAGE_KEY_MARKER: &[u8] = b"cfcd208495d565ef66e7dff9f98764da\0";

#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
pub const PROXY_ENV_KEYS: &[&str] = &[
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "ftp_proxy",
    "FTP_PROXY",
    "socks_proxy",
    "SOCKS_PROXY",
];

/// Parses NUL-delimited `/proc/<pid>/environ` bytes and returns sorted non-empty
/// proxy `KEY=VALUE` entries matching `PROXY_ENV_KEYS`.
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
pub fn parse_proxy_env_blob(raw: &[u8]) -> Vec<String> {
    let mut found = Vec::new();
    for part in raw.split(|&b| b == 0) {
        if part.is_empty() {
            continue;
        }
        let line = String::from_utf8_lossy(part);
        if let Some((k, v)) = line.split_once('=') {
            let kt = k.trim();
            let vt = v.trim();
            if !vt.is_empty() && PROXY_ENV_KEYS.iter().any(|pk| pk.eq_ignore_ascii_case(kt)) {
                found.push(format!("{}={}", kt, vt));
            }
        }
    }
    found.sort();
    found.dedup();
    found
}

#[derive(Debug, Clone, Copy)]
struct LoadSegment {
    p_flags: u32,
    p_offset: u64,
    p_vaddr: u64,
    p_filesz: u64,
    p_memsz: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
pub struct V2ImageKeySpec {
    pub mgr_ptr_rel: u64,
    pub mgr_vtable_off: Option<u64>,
    pub str_field_off: u64,
    pub xor_mask: [u8; 32],
}

fn read_u16_le(b: &[u8], off: usize) -> Option<u16> {
    let s = b.get(off..off + 2)?;
    Some(u16::from_le_bytes([s[0], s[1]]))
}

fn read_u32_le(b: &[u8], off: usize) -> Option<u32> {
    let s = b.get(off..off + 4)?;
    Some(u32::from_le_bytes([s[0], s[1], s[2], s[3]]))
}

fn read_u64_le(b: &[u8], off: usize) -> Option<u64> {
    let s = b.get(off..off + 8)?;
    Some(u64::from_le_bytes([
        s[0], s[1], s[2], s[3], s[4], s[5], s[6], s[7],
    ]))
}

fn is_padding_byte(b: u8) -> bool {
    matches!(b, 0xCC | 0x90 | 0xC3)
}

fn detect_prologue_start(seg: &[u8], lea_off: usize, seg_vaddr: u64) -> Option<usize> {
    let back_limit = lea_off.saturating_sub(512);
    let mut fallback_aligned: Option<usize> = None;

    let mut pos = lea_off;
    while pos > back_limit {
        pos -= 1;

        // 1. Direct CET endbr64 preceded by padding/ret or aligned to 16 bytes
        if pos + 4 <= seg.len() && &seg[pos..pos + 4] == b"\xf3\x0f\x1e\xfa" {
            let va = seg_vaddr + pos as u64;
            let has_pad = pos == 0 || is_padding_byte(seg[pos - 1]);
            if has_pad || (va % 16 == 0) {
                return Some(pos);
            }
        }

        // 2. Standard System V x86_64 frame prologue: push rbp; mov rbp, rsp (55 48 89 e5)
        if pos + 4 <= seg.len() && &seg[pos..pos + 4] == b"\x55\x48\x89\xe5" {
            if pos >= 4 && &seg[pos - 4..pos] == b"\xf3\x0f\x1e\xfa" {
                return Some(pos - 4);
            }
            let va = seg_vaddr + pos as u64;
            let has_pad = pos == 0 || is_padding_byte(seg[pos - 1]);
            if has_pad || (va % 16 == 0) {
                return Some(pos);
            }
        }

        // 3. Fallback: 16-byte aligned callee-saved register push right after CC/90/C3
        if fallback_aligned.is_none() && pos > 0 && is_padding_byte(seg[pos - 1]) {
            let va = seg_vaddr + pos as u64;
            let is_push = matches!(seg[pos], 0x55 | 0x53)
                || (pos + 2 <= seg.len()
                    && seg[pos] == 0x41
                    && matches!(seg[pos + 1], 0x54..=0x57));
            if is_push && (va % 16 == 0 || (pos >= 2 && seg[pos - 2] == 0xCC && seg[pos - 1] == 0xCC))
            {
                fallback_aligned = Some(pos);
            }
        }
    }

    fallback_aligned
}

fn parse_elf64_loads(elf: &[u8]) -> Result<Vec<LoadSegment>, String> {
    if elf.len() < 64 || &elf[0..4] != b"\x7fELF" {
        return Err("目标文件不是有效的 ELF 二进制文件".to_string());
    }
    if elf[4] != 2 || elf[5] != 1 {
        return Err("仅支持 64 位小端 ELF64 可执行文件".to_string());
    }
    if read_u16_le(elf, 18) != Some(62) {
        return Err("仅支持 x86_64 架构的微信 ELF 二进制".to_string());
    }

    let e_phoff = read_u64_le(elf, 32).ok_or("读取 e_phoff 失败")? as usize;
    let e_phentsize = read_u16_le(elf, 54).ok_or("读取 e_phentsize 失败")? as usize;
    let e_phnum = read_u16_le(elf, 56).ok_or("读取 e_phnum 失败")? as usize;
    if e_phentsize < 56 || e_phoff + e_phentsize * e_phnum > elf.len() {
        return Err("ELF Program Header 表范围异常".to_string());
    }

    let mut loads = Vec::new();
    for idx in 0..e_phnum {
        let off = e_phoff + idx * e_phentsize;
        if read_u32_le(elf, off) == Some(1) {
            let p_flags = read_u32_le(elf, off + 4).unwrap_or(0);
            let p_offset = read_u64_le(elf, off + 8).unwrap_or(0);
            let p_vaddr = read_u64_le(elf, off + 16).unwrap_or(0);
            let p_filesz = read_u64_le(elf, off + 32).unwrap_or(0);
            let p_memsz = read_u64_le(elf, off + 40).unwrap_or(p_filesz);
            if p_filesz > 0 && p_offset.saturating_add(p_filesz) <= elf.len() as u64 {
                loads.push(LoadSegment {
                    p_flags,
                    p_offset,
                    p_vaddr,
                    p_filesz,
                    p_memsz,
                });
            }
        }
    }
    if loads.is_empty() {
        return Err("未找到有效 ELF PT_LOAD 段".to_string());
    }
    Ok(loads)
}

fn va_in_loads(loads: &[LoadSegment], va: u64) -> bool {
    loads
        .iter()
        .any(|s| va >= s.p_vaddr && va < s.p_vaddr.saturating_add(s.p_memsz.max(s.p_filesz)))
}

fn va_to_elf_code_slice<'a>(
    elf: &'a [u8],
    loads: &[LoadSegment],
    va: u64,
    max_len: usize,
) -> Option<&'a [u8]> {
    for seg in loads {
        if (seg.p_flags & 1) == 0 {
            continue;
        }
        if va >= seg.p_vaddr && va < seg.p_vaddr.saturating_add(seg.p_filesz) {
            let start = seg.p_offset as usize + (va - seg.p_vaddr) as usize;
            let seg_end = (seg.p_offset + seg.p_filesz) as usize;
            let end = start.saturating_add(max_len).min(seg_end).min(elf.len());
            if start < end {
                return Some(&elf[start..end]);
            }
        }
    }
    None
}

/// Pure static ELF64 x86_64 analyzer: locates `"com.Tencent.WCDB.Config.Cipher\0"`,
/// finds its RIP-relative `LEA` reference in `.text`, and walks back to the function prologue.
/// Returns the relative offset from the lowest `PT_LOAD` segment (`entry_va - min_load_vaddr`).
pub fn find_wcdb_cipher_hook_offset_from_bytes(elf: &[u8]) -> Result<u64, String> {
    let loads = parse_elf64_loads(elf)?;

    let min_vaddr = loads.iter().map(|s| s.p_vaddr).min().unwrap_or(0);

    // Collect all string VAs matching `com.Tencent.WCDB.Config.Cipher\0`
    let mut str_vas: Vec<u64> = Vec::new();
    for seg in &loads {
        let start = seg.p_offset as usize;
        let end = (seg.p_offset + seg.p_filesz) as usize;
        let slice = &elf[start..end];
        let mut cursor = 0usize;
        while let Some(rel) = slice[cursor..]
            .windows(WCDB_CIPHER_MARKER.len())
            .position(|w| w == WCDB_CIPHER_MARKER)
        {
            let hit = cursor + rel;
            str_vas.push(seg.p_vaddr + hit as u64);
            cursor = hit + WCDB_CIPHER_MARKER.len();
        }
    }
    if str_vas.is_empty() {
        return Err("未在微信二进制中找到特征串 com.Tencent.WCDB.Config.Cipher".to_string());
    }

    // Search executable PT_LOAD segments for RIP-relative `LEA r64, [rip + disp32]`
    for seg in &loads {
        if (seg.p_flags & 1) == 0 {
            continue;
        }
        let start = seg.p_offset as usize;
        let end = (seg.p_offset + seg.p_filesz) as usize;
        let code = &elf[start..end];
        if code.len() < 7 {
            continue;
        }

        let mut i = 0usize;
        while i + 7 <= code.len() {
            let rex = code[i];
            if (rex == 0x48 || rex == 0x4C)
                && code[i + 1] == 0x8D
                && (code[i + 2] & 0xC7) == 0x05
            {
                let disp = i32::from_le_bytes([
                    code[i + 3],
                    code[i + 4],
                    code[i + 5],
                    code[i + 6],
                ]) as i64;
                let instr_va = (seg.p_vaddr + i as u64) as i64;
                let target_va = instr_va + 7 + disp;
                if target_va >= 0 && str_vas.contains(&(target_va as u64)) {
                    if let Some(entry_off) = detect_prologue_start(code, i, seg.p_vaddr) {
                        let entry_va = seg.p_vaddr + entry_off as u64;
                        return Ok(entry_va.saturating_sub(min_vaddr));
                    }
                    // Fallback: break directly at the LEA instruction if prologue wasn't recognized
                    return Ok((seg.p_vaddr + i as u64).saturating_sub(min_vaddr));
                }
            }
            i += 1;
        }
    }

    Err("找到了 WCDB 特征串，但未定位到引用它的 x86_64 指令".to_string())
}

#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
pub fn find_wcdb_cipher_hook_offset(binary_path: &Path) -> Result<u64, String> {
    let meta = fs::metadata(binary_path)
        .map_err(|e| format!("读取微信主程序 {} 失败: {}", binary_path.display(), e))?;
    if meta.len() > 512 * 1024 * 1024 {
        return Err(format!("目标 ELF 文件体积异常 ({} bytes)", meta.len()));
    }
    let mut f = File::open(binary_path)
        .map_err(|e| format!("打开微信主程序 {} 失败: {}", binary_path.display(), e))?;
    let mut buf = Vec::with_capacity(meta.len() as usize);
    f.read_to_end(&mut buf)
        .map_err(|e| format!("读取微信主程序失败: {}", e))?;
    find_wcdb_cipher_hook_offset_from_bytes(&buf)
}

fn find_unmask_helper_spec(code: &[u8]) -> Option<(u64, [u8; 32])> {
    let mut i = 0usize;
    while i < code.len() {
        let mut cur = i;
        if cur < code.len() && (0x40..=0x4F).contains(&code[cur]) {
            cur += 1;
        }
        if cur + 6 <= code.len() && code[cur] == 0xF6 {
            let modrm = code[cur + 1];
            let rm = modrm & 7;
            let (disp_opt, test_end) = if (0x80..=0x87).contains(&modrm)
                && rm != 4
                && rm != 5
                && cur + 7 <= code.len()
                && code[cur + 6] == 0x01
            {
                let disp = i32::from_le_bytes([
                    code[cur + 2],
                    code[cur + 3],
                    code[cur + 4],
                    code[cur + 5],
                ]);
                (Some(disp), cur + 7)
            } else if (0x40..=0x47).contains(&modrm)
                && rm != 4
                && rm != 5
                && cur + 4 <= code.len()
                && code[cur + 3] == 0x01
            {
                let disp = code[cur + 2] as i8 as i32;
                (Some(disp), cur + 4)
            } else {
                (None, cur)
            };

            if let Some(disp) = disp_opt {
                if disp >= 0x40 {
                    let scan_end = (test_end + 256).min(code.len());
                    let mut mask_bytes = Vec::with_capacity(32);
                    let mut j = test_end;
                    while j + 10 <= scan_end && mask_bytes.len() < 32 {
                        if (code[j] == 0x48 || code[j] == 0x49)
                            && (0xB8..=0xBF).contains(&code[j + 1])
                        {
                            mask_bytes.extend_from_slice(&code[j + 2..j + 10]);
                            j += 10;
                        } else {
                            j += 1;
                        }
                    }
                    if mask_bytes.len() == 32 {
                        let mut mask = [0u8; 32];
                        mask.copy_from_slice(&mask_bytes[..32]);
                        return Some((disp as u64, mask));
                    }
                }
            }
        }
        i += 1;
    }
    None
}

fn find_singleton_helper_spec(
    elf: &[u8],
    loads: &[LoadSegment],
    c1_va: u64,
    min_vaddr: u64,
) -> Option<(u64, Option<u64>)> {
    let code = va_to_elf_code_slice(elf, loads, c1_va, 160)?;
    let mut mgr_ptr_va: Option<u64> = None;
    let mut vtable_off: Option<u64> = None;

    let mut j = 0usize;
    while j + 7 <= code.len() {
        if (code[j] == 0x48 || code[j] == 0x4C)
            && code[j + 1] == 0x8B
            && (code[j + 2] & 0xC7) == 0x05
        {
            let disp =
                i32::from_le_bytes([code[j + 3], code[j + 4], code[j + 5], code[j + 6]]) as i64;
            let instr_va = (c1_va + j as u64) as i64;
            let target_va = instr_va + 7 + disp;
            if target_va >= min_vaddr as i64 && va_in_loads(loads, target_va as u64) {
                mgr_ptr_va = Some(target_va as u64);
                break;
            }
        }
        j += 1;
    }

    let mgr_va = mgr_ptr_va?;

    let mut k = j + 7;
    while k + 3 <= code.len() {
        if code[k] == 0xC3 || code[k] == 0xCC {
            break;
        }
        let mut p = k;
        if p < code.len() && (0x40..=0x4F).contains(&code[p]) {
            p += 1;
        }
        if p + 3 <= code.len() && code[p] == 0xFF {
            let modrm = code[p + 1];
            let reg = (modrm >> 3) & 7;
            let rm = modrm & 7;
            if (reg == 2 || reg == 4) && rm != 4 {
                if (modrm & 0xC0) == 0x40 {
                    let disp = code[p + 2] as i8;
                    if disp > 0 {
                        vtable_off = Some(disp as u64);
                        break;
                    }
                } else if (modrm & 0xC0) == 0x80 && p + 6 <= code.len() {
                    let disp = i32::from_le_bytes([
                        code[p + 2],
                        code[p + 3],
                        code[p + 4],
                        code[p + 5],
                    ]);
                    if disp > 0 {
                        vtable_off = Some(disp as u64);
                        break;
                    }
                }
            }
        }
        k += 1;
    }

    Some((mgr_va.saturating_sub(min_vaddr), vtable_off))
}

/// Inspects a tiny virtual getter function (e.g. `mov rax, [rdi + 0x68]; ret`) to extract the
/// struct offset pointing to the active `Account` object.
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
pub fn find_acct_field_offset_from_getter(code: &[u8]) -> Option<u64> {
    let limit = code.len().min(64);
    let mut i = 0usize;
    while i + 4 <= limit {
        if (code[i] == 0x48 || code[i] == 0x49 || code[i] == 0x4C) && code[i + 1] == 0x8B {
            let modrm = code[i + 2];
            let rm = modrm & 7;
            if rm != 4 {
                if (modrm & 0xC0) == 0x40 {
                    let disp = code[i + 3] as i8;
                    if disp > 0 {
                        return Some(disp as u64);
                    }
                } else if (modrm & 0xC0) == 0x80 && i + 7 <= limit {
                    let disp = i32::from_le_bytes([
                        code[i + 3],
                        code[i + 4],
                        code[i + 5],
                        code[i + 6],
                    ]);
                    if disp > 0 {
                        return Some(disp as u64);
                    }
                }
            }
        }
        i += 1;
    }
    None
}

/// Pure static ELF64 x86_64 analyzer for WeChat 4.1 V2 image AES key extraction:
/// locates `"cfcd208495d565ef66e7dff9f98764da\0"`, scans the enclosing call pair
/// (`get_account_singleton` -> `unmask_image_aes_key`), and extracts `mgr_ptr_rel`,
/// `vtable_off`, `str_field_off`, and the 32-byte XOR mask.
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
pub fn find_v2_image_key_spec_from_bytes(elf: &[u8]) -> Result<V2ImageKeySpec, String> {
    let loads = parse_elf64_loads(elf)?;
    let min_vaddr = loads.iter().map(|s| s.p_vaddr).min().unwrap_or(0);

    let mut str_vas: Vec<u64> = Vec::new();
    for seg in &loads {
        let start = seg.p_offset as usize;
        let end = (seg.p_offset + seg.p_filesz) as usize;
        let slice = &elf[start..end];
        let mut cursor = 0usize;
        while let Some(rel) = slice[cursor..]
            .windows(V1_IMAGE_KEY_MARKER.len())
            .position(|w| w == V1_IMAGE_KEY_MARKER)
        {
            let hit = cursor + rel;
            str_vas.push(seg.p_vaddr + hit as u64);
            cursor = hit + V1_IMAGE_KEY_MARKER.len();
        }
    }
    if str_vas.is_empty() {
        return Err("未在微信二进制中找到 V1/V2 图像密钥特征串".to_string());
    }

    for seg in &loads {
        if (seg.p_flags & 1) == 0 {
            continue;
        }
        let start = seg.p_offset as usize;
        let end = (seg.p_offset + seg.p_filesz) as usize;
        let code = &elf[start..end];
        if code.len() < 7 {
            continue;
        }

        let mut i = 0usize;
        while i + 7 <= code.len() {
            let rex = code[i];
            if (rex == 0x48 || rex == 0x4C)
                && code[i + 1] == 0x8D
                && (code[i + 2] & 0xC7) == 0x05
            {
                let disp = i32::from_le_bytes([
                    code[i + 3],
                    code[i + 4],
                    code[i + 5],
                    code[i + 6],
                ]) as i64;
                let instr_va = (seg.p_vaddr + i as u64) as i64;
                let target_va = instr_va + 7 + disp;
                if target_va >= 0 && str_vas.contains(&(target_va as u64)) {
                    let back_start = i.saturating_sub(256);
                    let mut c2_pos = i.saturating_sub(5);
                    while c2_pos >= back_start + 5 {
                        if code[c2_pos] == 0xE8 {
                            let d2 = i32::from_le_bytes([
                                code[c2_pos + 1],
                                code[c2_pos + 2],
                                code[c2_pos + 3],
                                code[c2_pos + 4],
                            ]) as i64;
                            let c2_va = (seg.p_vaddr + c2_pos as u64) as i64 + 5 + d2;
                            if c2_va > 0 {
                                if let Some(c2_slice) =
                                    va_to_elf_code_slice(elf, &loads, c2_va as u64, 384)
                                {
                                    if let Some((str_field_off, xor_mask)) =
                                        find_unmask_helper_spec(c2_slice)
                                    {
                                        let c1_min = c2_pos.saturating_sub(32).max(back_start);
                                        let c1_max = c2_pos.saturating_sub(5);
                                        let mut c1_pos = c1_max;
                                        while c1_pos >= c1_min {
                                            if code[c1_pos] == 0xE8 {
                                                let d1 = i32::from_le_bytes([
                                                    code[c1_pos + 1],
                                                    code[c1_pos + 2],
                                                    code[c1_pos + 3],
                                                    code[c1_pos + 4],
                                                ]) as i64;
                                                let c1_va =
                                                    (seg.p_vaddr + c1_pos as u64) as i64 + 5 + d1;
                                                if c1_va > 0 {
                                                    if let Some((mgr_ptr_rel, mgr_vtable_off)) =
                                                        find_singleton_helper_spec(
                                                            elf,
                                                            &loads,
                                                            c1_va as u64,
                                                            min_vaddr,
                                                        )
                                                    {
                                                        return Ok(V2ImageKeySpec {
                                                            mgr_ptr_rel,
                                                            mgr_vtable_off,
                                                            str_field_off,
                                                            xor_mask,
                                                        });
                                                    }
                                                }
                                            }
                                            if c1_pos == 0 {
                                                break;
                                            }
                                            c1_pos -= 1;
                                        }
                                    }
                                }
                            }
                        }
                        if c2_pos == 0 {
                            break;
                        }
                        c2_pos -= 1;
                    }
                }
            }
            i += 1;
        }
    }

    Err("找到了 V1/V2 图像密钥特征串，但未定位到匹配的账户解密函数链".to_string())
}

#[cfg(target_os = "linux")]
pub fn find_v2_image_key_spec_cached(binary_path: &Path) -> Result<V2ImageKeySpec, String> {
    use std::collections::BTreeMap;
    use std::sync::{Mutex, OnceLock};

    static CACHE: OnceLock<Mutex<BTreeMap<std::path::PathBuf, Result<V2ImageKeySpec, String>>>> =
        OnceLock::new();
    let cache = CACHE.get_or_init(|| Mutex::new(BTreeMap::new()));
    if let Ok(guard) = cache.lock() {
        if let Some(hit) = guard.get(binary_path) {
            return hit.clone();
        }
    }

    let res = (|| {
        let meta = fs::metadata(binary_path)
            .map_err(|e| format!("读取微信主程序 {} 失败: {}", binary_path.display(), e))?;
        if meta.len() > 512 * 1024 * 1024 {
            return Err(format!("目标 ELF 文件体积异常 ({} bytes)", meta.len()));
        }
        let mut f = File::open(binary_path)
            .map_err(|e| format!("打开微信主程序 {} 失败: {}", binary_path.display(), e))?;
        let mut buf = Vec::with_capacity(meta.len() as usize);
        f.read_to_end(&mut buf)
            .map_err(|e| format!("读取微信主程序失败: {}", e))?;
        find_v2_image_key_spec_from_bytes(&buf)
    })();

    if let Ok(mut guard) = cache.lock() {
        guard.insert(binary_path.to_path_buf(), res.clone());
    }
    res
}

#[cfg(target_os = "linux")]
mod linux_impl {
    use super::*;
    use crate::bridge::linux_backend::find_linux_wechat_pids;
    use crate::bridge::sqlcipher::{read_db_salt, try_derive_verified_key_for_db};
    use crate::core::platform_detect::which_exists;
    use std::collections::{BTreeMap, HashSet};
    use std::ffi::c_void;
    use std::io::{Seek, SeekFrom};
    use std::os::unix::process::CommandExt;
    use std::path::PathBuf;
    use std::process::{Command, Stdio};
    use std::thread;
    use std::time::{Duration, Instant};

    pub fn locate_wechat_binary() -> Option<PathBuf> {
        for pid in find_linux_wechat_pids() {
            if let Ok(exe) = fs::read_link(format!("/proc/{}/exe", pid)) {
                let s = exe.to_string_lossy();
                let clean = PathBuf::from(s.trim_end_matches(" (deleted)"));
                if clean.is_file() {
                    return Some(clean);
                }
            }
        }
        for fixed in [
            "/opt/wechat/wechat",
            "/usr/bin/wechat",
            "/usr/lib/wechat/wechat",
            "/opt/wechat-beta/wechat",
        ] {
            let p = PathBuf::from(fixed);
            if p.is_file() {
                return Some(p);
            }
        }
        if which_exists("wechat") {
            if let Ok(out) = Command::new("which").arg("wechat").output() {
                if out.status.success() {
                    let s = String::from_utf8_lossy(&out.stdout).trim().to_string();
                    let p = PathBuf::from(s);
                    if p.is_file() {
                        return Some(p);
                    }
                }
            }
        }
        None
    }

    pub fn stop_existing_wechat_gracefully() {
        let self_pid = std::process::id();
        let pids: Vec<u32> = find_linux_wechat_pids()
            .into_iter()
            .filter(|&p| p != self_pid)
            .collect();
        if pids.is_empty() {
            return;
        }
        for &pid in &pids {
            unsafe {
                libc::kill(pid as libc::pid_t, libc::SIGTERM);
            }
        }
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline {
            let alive = find_linux_wechat_pids()
                .into_iter()
                .any(|p| p != self_pid && pids.contains(&p));
            if !alive {
                return;
            }
            thread::sleep(Duration::from_millis(120));
        }
        for &pid in &pids {
            unsafe {
                libc::kill(pid as libc::pid_t, libc::SIGKILL);
            }
        }
        thread::sleep(Duration::from_millis(250));
    }

    fn find_load_base_in_maps(pid: i32, bin_path: &Path) -> Option<u64> {
        let canon = fs::canonicalize(bin_path).unwrap_or_else(|_| bin_path.to_path_buf());
        let target_name = bin_path
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("wechat");
        let maps = fs::read_to_string(format!("/proc/{}/maps", pid)).ok()?;
        let mut lowest: Option<u64> = None;
        let canon_s = canon.to_string_lossy();
        let raw_s = bin_path.to_string_lossy();

        for line in maps.lines() {
            let cols: Vec<&str> = line.split_whitespace().collect();
            if cols.len() < 6 {
                continue;
            }
            let map_path = cols[5..].join(" ");
            let matches_bin = map_path == canon_s
                || map_path == raw_s
                || map_path.ends_with(&format!("/{}", target_name));
            if !matches_bin {
                continue;
            }
            if let Some((start_s, _)) = cols[0].split_once('-') {
                if let Ok(addr) = u64::from_str_radix(start_s, 16) {
                    lowest = Some(lowest.map_or(addr, |prev| prev.min(addr)));
                }
            }
        }
        lowest
    }

    fn ptrace_peek_word(tid: i32, addr: u64) -> Result<libc::c_long, String> {
        unsafe {
            *libc::__errno_location() = 0;
            let val = libc::ptrace(
                libc::PTRACE_PEEKTEXT,
                tid as libc::pid_t,
                addr as *mut c_void,
                std::ptr::null_mut::<c_void>(),
            );
            let err = *libc::__errno_location();
            if val == -1 && err != 0 {
                return Err(std::io::Error::from_raw_os_error(err).to_string());
            }
            Ok(val)
        }
    }

    fn ptrace_poke_word(tid: i32, addr: u64, word: libc::c_long) -> Result<(), String> {
        unsafe {
            let rc = libc::ptrace(
                libc::PTRACE_POKETEXT,
                tid as libc::pid_t,
                addr as *mut c_void,
                word as *mut c_void,
            );
            if rc != 0 {
                return Err(std::io::Error::last_os_error().to_string());
            }
        }
        Ok(())
    }

    fn read_child_memory(tid: i32, addr: u64, len: usize) -> Option<Vec<u8>> {
        if addr < 0x10000 || len == 0 || len > 4096 {
            return None;
        }
        if let Ok(mut mem) = File::open(format!("/proc/{}/mem", tid)) {
            if mem.seek(SeekFrom::Start(addr)).is_ok() {
                let mut buf = vec![0u8; len];
                if mem.read_exact(&mut buf).is_ok() {
                    return Some(buf);
                }
            }
        }
        let aligned = addr & !7u64;
        let lead = (addr - aligned) as usize;
        let total = lead + len;
        let words = total.div_ceil(8);
        let mut raw = Vec::with_capacity(words * 8);
        for w in 0..words {
            let val = ptrace_peek_word(tid, aligned + (w as u64) * 8).ok()?;
            raw.extend_from_slice(&(val as u64).to_le_bytes());
        }
        Some(raw[lead..lead + len].to_vec())
    }

    fn collect_passphrase_candidates(tid: i32, regs: &libc::user_regs_struct) -> Vec<(Vec<u8>, bool)> {
        let mut out: Vec<(Vec<u8>, bool)> = Vec::new();
        let mut seen: HashSet<Vec<u8>> = HashSet::new();

        let mut push_slice = |bytes: &[u8]| {
            if bytes.len() >= 32 {
                // Case 1: 64-byte ASCII hex passphrase
                if bytes.len() >= 64 && bytes[..64].iter().all(|b| b.is_ascii_hexdigit()) {
                    if let Ok(hex_str) = std::str::from_utf8(&bytes[..64]) {
                        if let Ok(decoded) = hex::decode(hex_str) {
                            if decoded.len() == 32 && seen.insert(decoded.clone()) {
                                out.push((decoded, true));
                            }
                        }
                    }
                    let ascii = bytes[..64].to_vec();
                    if seen.insert(ascii.clone()) {
                        out.push((ascii, true));
                    }
                }
                // Case 2: 32-byte raw passphrase (require reasonable byte diversity)
                let slice32 = &bytes[..32];
                let uniq: HashSet<u8> = slice32.iter().copied().collect();
                if uniq.len() >= 8 && seen.insert(slice32.to_vec()) {
                    out.push((slice32.to_vec(), true));
                }
            }
        };

        let probe_regs = [regs.rsi, regs.rdx, regs.rcx, regs.rdi, regs.r8, regs.r9];
        for &ptr in &probe_regs {
            if ptr < 0x10000 {
                continue;
            }
            if let Some(buf) = read_child_memory(tid, ptr, 64) {
                push_slice(&buf);
                // Also probe WCDB UnsafeData / std::span / std::string-like fields (+0 and +8)
                for inner_off in [0usize, 8usize] {
                    if buf.len() >= inner_off + 16 {
                        let inner_ptr = u64::from_le_bytes([
                            buf[inner_off],
                            buf[inner_off + 1],
                            buf[inner_off + 2],
                            buf[inner_off + 3],
                            buf[inner_off + 4],
                            buf[inner_off + 5],
                            buf[inner_off + 6],
                            buf[inner_off + 7],
                        ]);
                        if inner_ptr >= 0x10000 {
                            if let Some(sub) = read_child_memory(tid, inner_ptr, 64) {
                                push_slice(&sub);
                            }
                        }
                    }
                }
            }
        }
        out
    }

    fn restore_and_detach_all(
        bp_addr: u64,
        orig_word: Option<libc::c_long>,
        tids: &HashSet<i32>,
        any_tid: Option<i32>,
    ) {
        if let (Some(orig), Some(tid)) = (orig_word, any_tid) {
            let _ = ptrace_poke_word(tid, bp_addr, orig);
        }
        for &t in tids {
            unsafe {
                if let (Some(orig), true) = (orig_word, bp_addr > 0) {
                    let _ = ptrace_poke_word(t, bp_addr, orig);
                }
                libc::ptrace(
                    libc::PTRACE_DETACH,
                    t as libc::pid_t,
                    std::ptr::null_mut::<c_void>(),
                    std::ptr::null_mut::<c_void>(),
                );
            }
        }
    }

    pub fn capture_passphrase_via_ptrace(
        wechat_bin: &Path,
        db_files: &BTreeMap<String, PathBuf>,
        timeout_secs: u64,
    ) -> Result<(String, BTreeMap<String, String>), String> {
        let hook_offset = find_wcdb_cipher_hook_offset(wechat_bin)?;

        // Choose a salted .db file to verify intercepted passphrase candidates quickly
        let (_, probe_db) = db_files
            .iter()
            .find(|(rel, p)| rel.contains("contact") && read_db_salt(p).is_some())
            .or_else(|| db_files.iter().find(|(_, p)| read_db_salt(p).is_some()))
            .ok_or_else(|| "未找到带有效 salt 的微信数据库文件，无法验证捕获的密钥".to_string())?;

        stop_existing_wechat_gracefully();

        let mut cmd = Command::new(wechat_bin);
        for key in PROXY_ENV_KEYS {
            cmd.env_remove(key);
        }
        cmd.env("no_proxy", "*")
            .env("NO_PROXY", "*")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        unsafe {
            cmd.pre_exec(|| {
                if libc::ptrace(
                    libc::PTRACE_TRACEME,
                    0,
                    std::ptr::null_mut::<c_void>(),
                    std::ptr::null_mut::<c_void>(),
                ) != 0
                {
                    return Err(std::io::Error::last_os_error());
                }
                Ok(())
            });
        }

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("启动微信并挂载 ptrace 失败: {}", e))?;
        let main_pid = child.id() as i32;

        // Wait for initial post-execve SIGTRAP
        let mut status: libc::c_int = 0;
        let wp = unsafe { libc::waitpid(main_pid, &mut status, 0) };
        if wp <= 0 {
            let _ = child.kill();
            return Err("等待被调试微信初始停止信号失败".to_string());
        }

        let opts = libc::PTRACE_O_TRACECLONE | libc::PTRACE_O_TRACEEXEC;
        unsafe {
            if libc::ptrace(
                libc::PTRACE_SETOPTIONS,
                main_pid,
                std::ptr::null_mut::<c_void>(),
                opts as *mut c_void,
            ) != 0
            {
                let err = std::io::Error::last_os_error();
                let _ = child.kill();
                return Err(format!("配置 ptrace 选项失败: {}", err));
            }
        }

        let load_base = find_load_base_in_maps(main_pid, wechat_bin)
            .ok_or_else(|| "无法从 /proc/<pid>/maps 解析微信加载基址".to_string())?;
        let bp_addr = load_base.saturating_add(hook_offset);
        let orig_word = ptrace_peek_word(main_pid, bp_addr).map_err(|e| {
            let _ = child.kill();
            format!("读取断点地址 0x{:x} 失败: {}", bp_addr, e)
        })?;
        let int3_word = (orig_word & !0xff_i64 as libc::c_long) | 0xcc_i64 as libc::c_long;
        ptrace_poke_word(main_pid, bp_addr, int3_word).map_err(|e| {
            let _ = child.kill();
            format!("写入 INT3 断点 0x{:x} 失败: {}", bp_addr, e)
        })?;

        let mut tracked_tids: HashSet<i32> = HashSet::new();
        tracked_tids.insert(main_pid);

        unsafe {
            libc::ptrace(
                libc::PTRACE_CONT,
                main_pid,
                std::ptr::null_mut::<c_void>(),
                std::ptr::null_mut::<c_void>(),
            );
        }

        let deadline = Instant::now() + Duration::from_secs(timeout_secs.max(15));
        let mut winning_passphrase: Option<(Vec<u8>, bool)> = None;
        let mut step_restore_tid: Option<i32> = None;

        while Instant::now() < deadline {
            let mut st: libc::c_int = 0;
            let pid = unsafe { libc::waitpid(-1, &mut st, libc::__WALL | libc::WNOHANG) };
            if pid == 0 {
                thread::sleep(Duration::from_millis(10));
                continue;
            }
            if pid < 0 {
                let err = std::io::Error::last_os_error();
                if err.raw_os_error() == Some(libc::EINTR) {
                    continue;
                }
                break;
            }

            if libc::WIFEXITED(st) || libc::WIFSIGNALED(st) {
                tracked_tids.remove(&pid);
                if tracked_tids.is_empty() {
                    break;
                }
                continue;
            }

            if !libc::WIFSTOPPED(st) {
                continue;
            }

            tracked_tids.insert(pid);
            let sig = libc::WSTOPSIG(st);
            let event = (st >> 16) & 0xffff;

            // Handle newly cloned threads
            if sig == libc::SIGTRAP && event == libc::PTRACE_EVENT_CLONE {
                let mut new_tid: libc::c_ulong = 0;
                unsafe {
                    libc::ptrace(
                        libc::PTRACE_GETEVENTMSG,
                        pid,
                        std::ptr::null_mut::<c_void>(),
                        &mut new_tid as *mut _ as *mut c_void,
                    );
                }
                if new_tid > 0 {
                    tracked_tids.insert(new_tid as i32);
                }
                unsafe {
                    libc::ptrace(
                        libc::PTRACE_CONT,
                        pid,
                        std::ptr::null_mut::<c_void>(),
                        std::ptr::null_mut::<c_void>(),
                    );
                }
                continue;
            }

            // Re-arm breakpoint after stepping over the original instruction
            if step_restore_tid == Some(pid) && sig == libc::SIGTRAP {
                let _ = ptrace_poke_word(pid, bp_addr, int3_word);
                step_restore_tid = None;
                unsafe {
                    libc::ptrace(
                        libc::PTRACE_CONT,
                        pid,
                        std::ptr::null_mut::<c_void>(),
                        std::ptr::null_mut::<c_void>(),
                    );
                }
                continue;
            }

            if sig == libc::SIGTRAP && event == 0 {
                let mut regs: libc::user_regs_struct = unsafe { std::mem::zeroed() };
                let got_regs = unsafe {
                    libc::ptrace(
                        libc::PTRACE_GETREGS,
                        pid,
                        std::ptr::null_mut::<c_void>(),
                        &mut regs as *mut _ as *mut c_void,
                    ) == 0
                };
                if got_regs && regs.rip == bp_addr + 1 {
                    // Restore original byte & rewind RIP so instruction can run cleanly
                    let _ = ptrace_poke_word(pid, bp_addr, orig_word);
                    regs.rip = bp_addr;
                    unsafe {
                        libc::ptrace(
                            libc::PTRACE_SETREGS,
                            pid,
                            std::ptr::null_mut::<c_void>(),
                            &regs as *const _ as *const c_void,
                        );
                    }

                    let cands = collect_passphrase_candidates(pid, &regs);
                    for (cand, is_pp) in cands {
                        if try_derive_verified_key_for_db(probe_db, &cand, is_pp).is_some() {
                            winning_passphrase = Some((cand, is_pp));
                            break;
                        }
                    }

                    if winning_passphrase.is_some() {
                        restore_and_detach_all(bp_addr, Some(orig_word), &tracked_tids, Some(pid));
                        break;
                    }

                    // Not the right call yet: single-step original instruction, then re-arm INT3
                    step_restore_tid = Some(pid);
                    unsafe {
                        libc::ptrace(
                            libc::PTRACE_SINGLESTEP,
                            pid,
                            std::ptr::null_mut::<c_void>(),
                            std::ptr::null_mut::<c_void>(),
                        );
                    }
                    continue;
                }
            }

            let forward_sig = if sig == libc::SIGTRAP || sig == libc::SIGSTOP {
                0
            } else {
                sig
            };
            unsafe {
                libc::ptrace(
                    libc::PTRACE_CONT,
                    pid,
                    std::ptr::null_mut::<c_void>(),
                    forward_sig as *mut c_void,
                );
            }
        }

        let Some((pp_bytes, is_pp)) = winning_passphrase else {
            restore_and_detach_all(bp_addr, Some(orig_word), &tracked_tids, Some(main_pid));
            return Err(format!(
                "等待超过 {} 秒未触发密钥断点，请确认已在微信窗口点击绿色「进入微信」完成登录",
                timeout_secs
            ));
        };

        // Derive all database keys in parallel using the captured master passphrase
        let pairs: Vec<(&String, &PathBuf)> = db_files.iter().collect();
        let derived_list: Vec<(String, Option<String>)> = thread::scope(|s| {
            let mut handles = Vec::with_capacity(pairs.len());
            for (rel, full) in pairs {
                let pp_ref = &pp_bytes;
                handles.push(s.spawn(move || {
                    let key_hex = try_derive_verified_key_for_db(full, pp_ref, is_pp).map(hex::encode);
                    (rel.clone(), key_hex)
                }));
            }
            handles
                .into_iter()
                .map(|h| h.join().unwrap_or_else(|_| (String::new(), None)))
                .collect()
        });

        let mut derived_map = BTreeMap::new();
        for (rel, kopt) in derived_list {
            if let Some(k) = kopt {
                derived_map.insert(rel, k);
            }
        }

        if derived_map.is_empty() {
            return Err("已捕获断点数据，但派生全部数据库密钥均失败".to_string());
        }

        let passphrase_str = if pp_bytes.len() == 32 {
            hex::encode(&pp_bytes)
        } else {
            String::from_utf8_lossy(&pp_bytes).to_string()
        };

        Ok((passphrase_str, derived_map))
    }

    fn read_mem_exact(mem_f: &File, addr: u64, len: usize) -> Option<Vec<u8>> {
        use std::os::unix::fs::FileExt;
        if addr < 0x10000 || len == 0 || len > 4096 {
            return None;
        }
        let mut buf = vec![0u8; len];
        mem_f.read_exact_at(&mut buf, addr).ok()?;
        Some(buf)
    }

    fn read_mem_u64(mem_f: &File, addr: u64) -> Option<u64> {
        let b = read_mem_exact(mem_f, addr, 8)?;
        Some(u64::from_le_bytes([
            b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7],
        ]))
    }

    fn find_binary_base_in_pid(pid: u32, bin_path: &Path) -> Option<u64> {
        let maps = fs::read_to_string(format!("/proc/{}/maps", pid)).ok()?;
        let bin_str = bin_path.to_string_lossy();
        let bin_name = bin_path.file_name().and_then(|s| s.to_str()).unwrap_or("wechat");
        let mut min_start: Option<u64> = None;
        for line in maps.lines() {
            let trimmed = line.trim();
            if !(trimmed.ends_with(bin_str.as_ref()) || trimmed.ends_with(&format!("/{}", bin_name))) {
                continue;
            }
            let Some(range) = trimmed.split_whitespace().next() else {
                continue;
            };
            let Some((start_hex, _)) = range.split_once('-') else {
                continue;
            };
            if let Ok(addr) = u64::from_str_radix(start_hex, 16) {
                min_start = Some(min_start.map_or(addr, |cur| cur.min(addr)));
            }
        }
        min_start
    }

    fn decode_obfuscated_libcxx_aes_string(
        mem_f: &File,
        str_addr: u64,
        xor_mask: &[u8; 32],
    ) -> Option<String> {
        let raw_hdr = read_mem_exact(mem_f, str_addr, 24)?;
        let cipher_bytes = if (raw_hdr[0] & 1) == 0 {
            let len = (raw_hdr[0] >> 1) as usize;
            if len == 0 || len > 22 {
                return None;
            }
            raw_hdr[1..1 + len].to_vec()
        } else {
            let len = u64::from_le_bytes([
                raw_hdr[8],
                raw_hdr[9],
                raw_hdr[10],
                raw_hdr[11],
                raw_hdr[12],
                raw_hdr[13],
                raw_hdr[14],
                raw_hdr[15],
            ]) as usize;
            let data_ptr = u64::from_le_bytes([
                raw_hdr[16],
                raw_hdr[17],
                raw_hdr[18],
                raw_hdr[19],
                raw_hdr[20],
                raw_hdr[21],
                raw_hdr[22],
                raw_hdr[23],
            ]);
            if !(16..=128).contains(&len) {
                return None;
            }
            read_mem_exact(mem_f, data_ptr, len)?
        };
        if cipher_bytes.len() != 32 {
            return None;
        }
        let plain: Vec<u8> = cipher_bytes
            .iter()
            .enumerate()
            .map(|(i, b)| b ^ xor_mask[i % 32])
            .collect();
        if plain.iter().all(|b| b.is_ascii_hexdigit()) {
            Some(String::from_utf8_lossy(&plain).to_ascii_lowercase())
        } else {
            None
        }
    }

    /// Reads the live WeChat 4.1 V2 image AES-128 key (32-char lowercase hex string,
    /// first 16 ASCII bytes = AES-128-ECB key) from the running WeChat process memory.
    pub fn extract_v2_image_aes_key_from_wechat_pid() -> Option<String> {
        let bin_path = locate_wechat_binary()?;
        let spec = find_v2_image_key_spec_cached(&bin_path).ok()?;

        for pid in find_linux_wechat_pids() {
            let Some(base) = find_binary_base_in_pid(pid, &bin_path) else {
                continue;
            };
            let Ok(mem_f) = File::open(format!("/proc/{}/mem", pid)) else {
                continue;
            };
            let Some(mgr_ptr) = read_mem_u64(&mem_f, base.saturating_add(spec.mgr_ptr_rel)) else {
                continue;
            };
            if mgr_ptr < 0x10000 {
                continue;
            }

            let mut candidate_acct_ptrs: Vec<u64> = Vec::new();
            if let Some(voff) = spec.mgr_vtable_off {
                if let Some(vtable) = read_mem_u64(&mem_f, mgr_ptr) {
                    if let Some(getter_va) = read_mem_u64(&mem_f, vtable.saturating_add(voff)) {
                        if let Some(getter_code) = read_mem_exact(&mem_f, getter_va, 64) {
                            if let Some(acct_off) = find_acct_field_offset_from_getter(&getter_code)
                            {
                                if let Some(acct) =
                                    read_mem_u64(&mem_f, mgr_ptr.saturating_add(acct_off))
                                {
                                    candidate_acct_ptrs.push(acct);
                                }
                            }
                        }
                    }
                }
                if let Some(acct) = read_mem_u64(&mem_f, mgr_ptr.saturating_add(voff)) {
                    if !candidate_acct_ptrs.contains(&acct) {
                        candidate_acct_ptrs.push(acct);
                    }
                }
            } else if let Some(acct) = read_mem_u64(&mem_f, mgr_ptr.saturating_add(0x68)) {
                candidate_acct_ptrs.push(acct);
            }

            for acct_ptr in candidate_acct_ptrs {
                if let Some(key) = decode_obfuscated_libcxx_aes_string(
                    &mem_f,
                    acct_ptr.saturating_add(spec.str_field_off),
                    &spec.xor_mask,
                ) {
                    return Some(key);
                }
            }
        }
        None
    }
}

#[cfg(target_os = "linux")]
pub use linux_impl::{
    capture_passphrase_via_ptrace, extract_v2_image_aes_key_from_wechat_pid, locate_wechat_binary,
    stop_existing_wechat_gracefully,
};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_find_wcdb_cipher_hook_offset_from_synthetic_elf64() {
        // Minimal valid x86_64 ELF64 binary with one RX segment and one RO segment
        let mut elf = vec![0u8; 0x3000];
        elf[0..4].copy_from_slice(b"\x7fELF");
        elf[4] = 2; // ELFCLASS64
        elf[5] = 1; // ELFDATA2LSB
        elf[6] = 1; // EV_CURRENT
        elf[16..18].copy_from_slice(&3u16.to_le_bytes()); // ET_DYN
        elf[18..20].copy_from_slice(&62u16.to_le_bytes()); // EM_X86_64
        elf[32..40].copy_from_slice(&64u64.to_le_bytes()); // e_phoff
        elf[54..56].copy_from_slice(&56u16.to_le_bytes()); // e_phentsize
        elf[56..58].copy_from_slice(&2u16.to_le_bytes()); // e_phnum

        // PHDR 0: PT_LOAD RX (offset=0x1000, vaddr=0x1000, filesz=0x1000, flags=5)
        let ph0 = 64usize;
        elf[ph0..ph0 + 4].copy_from_slice(&1u32.to_le_bytes()); // PT_LOAD
        elf[ph0 + 4..ph0 + 8].copy_from_slice(&5u32.to_le_bytes()); // PF_R | PF_X
        elf[ph0 + 8..ph0 + 16].copy_from_slice(&0x1000u64.to_le_bytes());
        elf[ph0 + 16..ph0 + 24].copy_from_slice(&0x1000u64.to_le_bytes());
        elf[ph0 + 24..ph0 + 32].copy_from_slice(&0x1000u64.to_le_bytes());
        elf[ph0 + 32..ph0 + 40].copy_from_slice(&0x1000u64.to_le_bytes());
        elf[ph0 + 40..ph0 + 48].copy_from_slice(&0x1000u64.to_le_bytes());

        // PHDR 1: PT_LOAD RO (offset=0x2000, vaddr=0x2000, filesz=0x1000, flags=4)
        let ph1 = 64usize + 56;
        elf[ph1..ph1 + 4].copy_from_slice(&1u32.to_le_bytes());
        elf[ph1 + 4..ph1 + 8].copy_from_slice(&4u32.to_le_bytes()); // PF_R
        elf[ph1 + 8..ph1 + 16].copy_from_slice(&0x2000u64.to_le_bytes());
        elf[ph1 + 16..ph1 + 24].copy_from_slice(&0x2000u64.to_le_bytes());
        elf[ph1 + 24..ph1 + 32].copy_from_slice(&0x2000u64.to_le_bytes());
        elf[ph1 + 32..ph1 + 40].copy_from_slice(&0x1000u64.to_le_bytes());
        elf[ph1 + 40..ph1 + 48].copy_from_slice(&0x1000u64.to_le_bytes());

        // Put WCDB cipher string in RO segment at 0x2100
        let str_off = 0x2100usize;
        elf[str_off..str_off + WCDB_CIPHER_MARKER.len()].copy_from_slice(WCDB_CIPHER_MARKER);

        // Put `CC CC` padding + `endbr64` + `push rbp; mov rbp, rsp` + body + `lea rdi, [rip + disp32]` at 0x1020
        let fn_start = 0x1020usize;
        elf[fn_start - 2] = 0xCC;
        elf[fn_start - 1] = 0xCC;
        elf[fn_start..fn_start + 4].copy_from_slice(b"\xf3\x0f\x1e\xfa"); // endbr64
        elf[fn_start + 4..fn_start + 8].copy_from_slice(b"\x55\x48\x89\xe5"); // push rbp; mov rbp, rsp

        let lea_off = 0x1040usize; // VA 0x1040, next IP = 0x1047, target = 0x2100 => disp = 0x10b9
        let disp: i32 = (str_off as i64 - (lea_off as i64 + 7)) as i32;
        elf[lea_off] = 0x48;
        elf[lea_off + 1] = 0x8D;
        elf[lea_off + 2] = 0x3D; // mod=00 reg=7(rdi) rm=5(rip+disp32) -> 0x3D & 0xC7 == 0x05
        elf[lea_off + 3..lea_off + 7].copy_from_slice(&disp.to_le_bytes());

        let hook_off = find_wcdb_cipher_hook_offset_from_bytes(&elf).unwrap();
        // Relative to min_vaddr (0x1000): 0x1020 - 0x1000 = 0x20
        assert_eq!(hook_off, 0x20);
    }

    #[test]
    fn test_parse_proxy_env_blob() {
        let blob = b"DISPLAY=:10.0\0http_proxy=http://127.0.0.1:7890\0https_proxy=http://127.0.0.1:7890\0ALL_PROXY=socks5://127.0.0.1:7890\0empty_proxy=\0no_proxy=*\0LANG=zh_CN.UTF-8\0";
        let got = parse_proxy_env_blob(blob);
        assert_eq!(
            got,
            vec![
                "ALL_PROXY=socks5://127.0.0.1:7890".to_string(),
                "http_proxy=http://127.0.0.1:7890".to_string(),
                "https_proxy=http://127.0.0.1:7890".to_string(),
            ]
        );
    }

    #[test]
    fn test_find_v2_image_key_spec_from_synthetic_elf64() {
        let mut elf = vec![0u8; 0x4000];
        elf[0..4].copy_from_slice(b"\x7fELF");
        elf[4] = 2; // ELFCLASS64
        elf[5] = 1; // ELFDATA2LSB
        elf[6] = 1; // EV_CURRENT
        elf[16..18].copy_from_slice(&3u16.to_le_bytes()); // ET_DYN
        elf[18..20].copy_from_slice(&62u16.to_le_bytes()); // EM_X86_64
        elf[32..40].copy_from_slice(&64u64.to_le_bytes()); // e_phoff
        elf[54..56].copy_from_slice(&56u16.to_le_bytes()); // e_phentsize
        elf[56..58].copy_from_slice(&3u16.to_le_bytes()); // e_phnum

        let write_ph = |buf: &mut [u8], idx: usize, flags: u32, off: u64, va: u64, sz: u64| {
            let p = 64 + idx * 56;
            buf[p..p + 4].copy_from_slice(&1u32.to_le_bytes());
            buf[p + 4..p + 8].copy_from_slice(&flags.to_le_bytes());
            buf[p + 8..p + 16].copy_from_slice(&off.to_le_bytes());
            buf[p + 16..p + 24].copy_from_slice(&va.to_le_bytes());
            buf[p + 24..p + 32].copy_from_slice(&va.to_le_bytes());
            buf[p + 32..p + 40].copy_from_slice(&sz.to_le_bytes());
            buf[p + 40..p + 48].copy_from_slice(&sz.to_le_bytes());
        };
        write_ph(&mut elf, 0, 5, 0x1000, 0x1000, 0x1000); // RX
        write_ph(&mut elf, 1, 4, 0x2000, 0x2000, 0x1000); // RO
        write_ph(&mut elf, 2, 6, 0x3000, 0x3000, 0x1000); // RW

        // RO string at 0x2100
        elf[0x2100..0x2100 + V1_IMAGE_KEY_MARKER.len()].copy_from_slice(V1_IMAGE_KEY_MARKER);

        // Helper 1 (at 0x1020): mov rax, [rip + disp32 -> 0x3010]; call qword ptr [rax + 0x68]; ret
        let d_mgr = (0x3010i64 - (0x1020i64 + 7)) as i32;
        elf[0x1020..0x1023].copy_from_slice(&[0x48, 0x8B, 0x05]);
        elf[0x1023..0x1027].copy_from_slice(&d_mgr.to_le_bytes());
        elf[0x1027..0x102B].copy_from_slice(&[0xFF, 0x50, 0x68, 0xC3]);

        // Helper 2 (at 0x1040): test byte ptr [rsi + 0x228], 1; 4 x movabs rdx, imm64; ret
        elf[0x1040..0x1047].copy_from_slice(&[0xF6, 0x86, 0x28, 0x02, 0x00, 0x00, 0x01]);
        let masks: [u64; 4] = [
            0x51f70b64beb09b10,
            0xcd1dff6f3793eb81,
            0x276f0bab37b642ad,
            0xc35f7b6017316f6c,
        ];
        for (idx, m) in masks.iter().enumerate() {
            let p = 0x1047 + idx * 10;
            elf[p] = 0x48;
            elf[p + 1] = 0xBA;
            elf[p + 2..p + 10].copy_from_slice(&m.to_le_bytes());
        }
        elf[0x1047 + 40] = 0xC3;

        // Caller at 0x1100: call 0x1020; nop; nop; call 0x1040; lea rdi, [rip + disp32 -> 0x2100]
        let c1_disp = (0x1020i64 - (0x1100i64 + 5)) as i32;
        elf[0x1100] = 0xE8;
        elf[0x1101..0x1105].copy_from_slice(&c1_disp.to_le_bytes());
        elf[0x1105] = 0x90;
        elf[0x1106] = 0x90;
        let c2_disp = (0x1040i64 - (0x1107i64 + 5)) as i32;
        elf[0x1107] = 0xE8;
        elf[0x1108..0x110C].copy_from_slice(&c2_disp.to_le_bytes());
        let lea_disp = (0x2100i64 - (0x110Ci64 + 7)) as i32;
        elf[0x110C..0x110F].copy_from_slice(&[0x48, 0x8D, 0x3D]);
        elf[0x110F..0x1113].copy_from_slice(&lea_disp.to_le_bytes());

        let spec = find_v2_image_key_spec_from_bytes(&elf).unwrap();
        assert_eq!(spec.mgr_ptr_rel, 0x2010); // 0x3010 - min_vaddr(0x1000)
        assert_eq!(spec.mgr_vtable_off, Some(0x68));
        assert_eq!(spec.str_field_off, 0x228);
        let mut expected_mask = [0u8; 32];
        for (idx, m) in masks.iter().enumerate() {
            expected_mask[idx * 8..(idx + 1) * 8].copy_from_slice(&m.to_le_bytes());
        }
        assert_eq!(spec.xor_mask, expected_mask);

        // Also test getter offset inspection: mov rax, [rdi + 0x68]; ret
        let getter = [0x48, 0x8B, 0x47, 0x68, 0xC3];
        assert_eq!(find_acct_field_offset_from_getter(&getter), Some(0x68));
    }

    #[cfg(target_os = "linux")]
    #[test]
    #[ignore = "requires live running WeChat 4.1 process on Linux"]
    fn test_live_wechat_v2_image_key_and_decode() {
        let key_str = extract_v2_image_aes_key_from_wechat_pid()
            .expect("expected live WeChat process to expose V2 image AES key");
        assert_eq!(key_str.len(), 32);
        let aes_bytes = crate::bridge::media_resolver::parse_v2_aes_key_bytes(&key_str).unwrap();

        let db_res = crate::bridge::linux_backend::detect_db_dir_detailed("");
        let db_dir = db_res.path.expect("expected live xwechat_files directory");
        let tmp = tempfile::tempdir().unwrap();
        let ks = crate::bridge::sqlcipher::WeChatKeyStore::new(tmp.path().join("keys.json"));
        let db = crate::bridge::sqlcipher::WeChatDb::open(db_dir, ks)
            .expect("expected WeChatDb account_dir resolution");

        let xor_key = crate::bridge::media_resolver::detect_account_xor_key(
            &db.account_dir,
            &aes_bytes,
        );
        let verified = crate::bridge::media_resolver::verify_v2_image_keys_on_account(
            &db.account_dir,
            &aes_bytes,
            xor_key,
        )
        .expect("expected V2 sample .dat image to decode cleanly");

        println!(
            "[LIVE VERIFY] V2 AES={}*** | XOR={:?} | sample={} -> {} {}x{}",
            &key_str[..8],
            xor_key.map(|x| format!("0x{:02X}", x)),
            verified.0.display(),
            verified.1,
            verified.2,
            verified.3
        );
    }
}
