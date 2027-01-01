//! Silven native image operations library (`silven_img.dll`).
//! Includes PhotoCraft 0.25.0 `magnetic.rs` (MIT, see silven/assets/PhotoCraft-LICENSE.txt).
#![allow(dead_code)]

extern crate self as photocraft_geom;
mod geom;
pub use geom::Rect;

mod aurora;
mod color_ops;
mod loop_trace;
mod magnetic;

use std::slice;

#[inline]
fn valid_dims(w: usize, h: usize, max_px: usize) -> Option<usize> {
    if w == 0 || h == 0 || w > 65_536 || h > 65_536 {
        return None;
    }
    let n = w.checked_mul(h)?;
    if n > max_px {
        return None;
    }
    Some(n)
}

#[inline]
fn check_stride(w: usize, bpp: usize, stride: usize) -> bool {
    w.checked_mul(bpp).is_some_and(|min_s| stride >= min_s)
}

#[inline]
fn buf_len(h: usize, stride: usize) -> Option<usize> {
    h.checked_mul(stride)
}

/// Computes a 0..255 Gray8 color mask from straight RGBA8 source pixels.
/// Returns 1 if non-empty mask written, 0 otherwise.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_color_mask(
    w: usize,
    h: usize,
    rgba: *const u8,
    stride: usize,
    seed_x: i32,
    seed_y: i32,
    tolerance: f64,
    contiguous: i32,
    smooth: i32,
    metric: i32,
    rule: i32,
    bound: i32,
    allow_transparent_seed: i32,
    protect_thin: i32,
    sample_size: i32,
    clip_mask: *const u8,
    clip_stride: usize,
    out_mask: *mut u8,
    out_stride: usize,
    stop: extern "C" fn() -> i32,
) -> i32 {
    if rgba.is_null() || out_mask.is_null() {
        return 0;
    }
    if valid_dims(w, h, 134_217_728).is_none()
        || !check_stride(w, 4, stride)
        || !check_stride(w, 1, out_stride)
    {
        return 0;
    }
    let (Some(rgba_len), Some(out_len)) = (buf_len(h, stride), buf_len(h, out_stride)) else {
        return 0;
    };
    let clip_ok = if clip_mask.is_null() {
        None
    } else if !check_stride(w, 1, clip_stride) {
        return 0;
    } else {
        let Some(clen) = buf_len(h, clip_stride) else { return 0; };
        Some((clip_mask, clen, clip_stride))
    };
    std::panic::catch_unwind(|| {
        let src = unsafe { slice::from_raw_parts(rgba, rgba_len) };
        let dst = unsafe { slice::from_raw_parts_mut(out_mask, out_len) };
        let clip = clip_ok.map(|(ptr, len, cs)| (unsafe { slice::from_raw_parts(ptr, len) }, cs));
        let cancel = || stop() != 0;
        let Some(mask) = color_ops::compute_color_mask(
            w,
            h,
            src,
            stride,
            seed_x,
            seed_y,
            tolerance,
            contiguous != 0,
            smooth != 0,
            metric,
            rule,
            bound,
            allow_transparent_seed != 0,
            protect_thin != 0,
            sample_size,
            clip,
            &cancel,
        ) else {
            return 0;
        };
        let mut any = false;
        for y in 0..h {
            let srow = &mask[y * w..(y + 1) * w];
            let drow = &mut dst[y * out_stride..y * out_stride + w];
            drow.copy_from_slice(srow);
            if !any && srow.iter().any(|&v| v != 0) {
                any = true;
            }
        }
        i32::from(any)
    })
    .unwrap_or(0)
}

/// Applies Paint Bucket flood fill directly onto straight RGBA8 `target`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_flood_fill(
    w: usize,
    h: usize,
    target: *mut u8,
    target_stride: usize,
    sample: *const u8,
    sample_stride: usize,
    seed_x: i32,
    seed_y: i32,
    r: u8,
    g: u8,
    b: u8,
    tolerance: f64,
    opacity: f32,
    contiguous: i32,
    anti_alias: i32,
    metric: i32,
    rule: i32,
    bound: i32,
    clip_mask: *const u8,
    clip_stride: usize,
    stop: extern "C" fn() -> i32,
) -> i32 {
    if target.is_null() || sample.is_null() {
        return 0;
    }
    if valid_dims(w, h, 134_217_728).is_none()
        || !check_stride(w, 4, target_stride)
        || !check_stride(w, 4, sample_stride)
    {
        return 0;
    }
    let (Some(tlen), Some(slen)) = (buf_len(h, target_stride), buf_len(h, sample_stride)) else {
        return 0;
    };
    let clip_ok = if clip_mask.is_null() {
        None
    } else if !check_stride(w, 1, clip_stride) {
        return 0;
    } else {
        let Some(clen) = buf_len(h, clip_stride) else { return 0; };
        Some((clip_mask, clen, clip_stride))
    };
    std::panic::catch_unwind(|| {
        let cancel = || stop() != 0;
        let mask = {
            let src = unsafe { slice::from_raw_parts(sample, slen) };
            let clip = clip_ok.map(|(ptr, len, cs)| (unsafe { slice::from_raw_parts(ptr, len) }, cs));
            let Some(m) = color_ops::compute_color_mask(
                w, h, src, sample_stride, seed_x, seed_y, tolerance,
                contiguous != 0, anti_alias != 0, metric, rule, bound,
                true, true, 1, clip, &cancel,
            ) else {
                return 0;
            };
            m
        };
        let dst = unsafe { slice::from_raw_parts_mut(target, tlen) };
        i32::from(color_ops::apply_flood_fill(w, h, dst, target_stride, &mask, r, g, b, opacity, &cancel))
    })
    .unwrap_or(0)
}

/// Applies Magic Recolor directly onto straight RGBA8 `target`. `flat != 0` uses flat replace.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_recolor_region(
    w: usize,
    h: usize,
    target: *mut u8,
    target_stride: usize,
    sample: *const u8,
    sample_stride: usize,
    seed_x: i32,
    seed_y: i32,
    r: u8,
    g: u8,
    b: u8,
    tolerance: f64,
    opacity: f32,
    contiguous: i32,
    anti_alias: i32,
    flat: i32,
    metric: i32,
    rule: i32,
    bound: i32,
    clip_mask: *const u8,
    clip_stride: usize,
    stop: extern "C" fn() -> i32,
) -> i32 {
    if target.is_null() || sample.is_null() {
        return 0;
    }
    if valid_dims(w, h, 134_217_728).is_none()
        || !check_stride(w, 4, target_stride)
        || !check_stride(w, 4, sample_stride)
    {
        return 0;
    }
    let (Some(tlen), Some(slen)) = (buf_len(h, target_stride), buf_len(h, sample_stride)) else {
        return 0;
    };
    let clip_ok = if clip_mask.is_null() {
        None
    } else if !check_stride(w, 1, clip_stride) {
        return 0;
    } else {
        let Some(clen) = buf_len(h, clip_stride) else { return 0; };
        Some((clip_mask, clen, clip_stride))
    };
    std::panic::catch_unwind(|| {
        let cancel = || stop() != 0;
        let mask = {
            let src = unsafe { slice::from_raw_parts(sample, slen) };
            let clip = clip_ok.map(|(ptr, len, cs)| (unsafe { slice::from_raw_parts(ptr, len) }, cs));
            let Some(m) = color_ops::compute_color_mask(
                w, h, src, sample_stride, seed_x, seed_y, tolerance,
                contiguous != 0, anti_alias != 0, metric, rule, bound,
                false, true, 1, clip, &cancel,
            ) else {
                return 0;
            };
            m
        };
        let dst = unsafe { slice::from_raw_parts_mut(target, tlen) };
        i32::from(color_ops::apply_recolor(w, h, dst, target_stride, &mask, r, g, b, opacity, flat != 0, &cancel))
    })
    .unwrap_or(0)
}

/// Applies Magic Eraser background removal directly onto straight RGBA8 `target`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_erase_background(
    w: usize,
    h: usize,
    target: *mut u8,
    target_stride: usize,
    sample: *const u8,
    sample_stride: usize,
    seed_x: i32,
    seed_y: i32,
    tolerance: f64,
    opacity: f32,
    contiguous: i32,
    anti_alias: i32,
    metric: i32,
    rule: i32,
    bound: i32,
    stop: extern "C" fn() -> i32,
) -> i32 {
    if target.is_null() || sample.is_null() {
        return 0;
    }
    if valid_dims(w, h, 134_217_728).is_none()
        || !check_stride(w, 4, target_stride)
        || !check_stride(w, 4, sample_stride)
    {
        return 0;
    }
    let (Some(tlen), Some(slen)) = (buf_len(h, target_stride), buf_len(h, sample_stride)) else {
        return 0;
    };
    std::panic::catch_unwind(|| {
        let cancel = || stop() != 0;
        let mask = {
            let src = unsafe { slice::from_raw_parts(sample, slen) };
            let Some(m) = color_ops::compute_color_mask(
                w, h, src, sample_stride, seed_x, seed_y, tolerance,
                contiguous != 0, anti_alias != 0, metric, rule, bound,
                false, true, 1, None, &cancel,
            ) else {
                return 0;
            };
            m
        };
        let dst = unsafe { slice::from_raw_parts_mut(target, tlen) };
        i32::from(color_ops::apply_erase_mask(w, h, dst, target_stride, &mask, opacity, &cancel))
    })
    .unwrap_or(0)
}

/// Fast 4-connected scanline magic eraser matching magic_erase.py contract.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_magic_erase(
    w: usize,
    h: usize,
    rgba: *mut u8,
    stride: usize,
    seed_x: i32,
    seed_y: i32,
    tolerance: i32,
    stop: extern "C" fn() -> i32,
) -> i32 {
    if rgba.is_null() || valid_dims(w, h, 134_217_728).is_none() || !check_stride(w, 4, stride) {
        return 0;
    }
    let Some(len) = buf_len(h, stride) else { return 0; };
    std::panic::catch_unwind(|| {
        let buf = unsafe { slice::from_raw_parts_mut(rgba, len) };
        let cancel = || stop() != 0;
        i32::from(color_ops::magic_erase_rgba(w, h, buf, stride, seed_x, seed_y, tolerance, &cancel))
    })
    .unwrap_or(0)
}

/// Builds a marching-ants ARGB32 outline image from a Gray8 mask.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_selection_outline(
    w: usize,
    h: usize,
    mask: *const u8,
    mask_stride: usize,
    out_argb: *mut u32,
    out_stride_bytes: usize,
) -> i32 {
    if mask.is_null() || out_argb.is_null() || valid_dims(w, h, 67_108_864).is_none() {
        return 0;
    }
    if !check_stride(w, 1, mask_stride) || !check_stride(w, 4, out_stride_bytes) || out_stride_bytes % 4 != 0 {
        return 0;
    }
    let out_stride_px = out_stride_bytes / 4;
    let (Some(mlen), Some(olen)) = (buf_len(h, mask_stride), buf_len(h, out_stride_px)) else {
        return 0;
    };
    std::panic::catch_unwind(|| {
        let m = unsafe { slice::from_raw_parts(mask, mlen) };
        let o = unsafe { slice::from_raw_parts_mut(out_argb, olen) };
        color_ops::selection_outline_from_mask(w, h, m, mask_stride, o, out_stride_px);
        1
    })
    .unwrap_or(0)
}

/// Converts a Gray8 mask to coalesced RLE rectangles (x, y, rw, rh).
/// Return codes: 1 = ok (count in *out_count), 0 = empty/cancelled/error, 2 = exceeded max_runs.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_mask_to_runs(
    w: usize,
    h: usize,
    mask: *const u8,
    stride: usize,
    threshold: u8,
    max_runs: usize,
    out_xywh: *mut i32,
    out_count: *mut usize,
    stop: extern "C" fn() -> i32,
) -> i32 {
    if mask.is_null() || out_xywh.is_null() || out_count.is_null() || valid_dims(w, h, 134_217_728).is_none() {
        return 0;
    }
    if !check_stride(w, 1, stride) {
        return 0;
    }
    let Some(mlen) = buf_len(h, stride) else { return 0; };
    let Some(olen) = max_runs.checked_mul(4) else { return 0; };
    std::panic::catch_unwind(|| {
        let m = unsafe { slice::from_raw_parts(mask, mlen) };
        let out = unsafe { slice::from_raw_parts_mut(out_xywh, olen) };
        let cancel = || stop() != 0;
        match color_ops::mask_to_runs(w, h, m, stride, threshold, max_runs, out, &cancel) {
            Ok(0) => {
                unsafe { *out_count = 0; }
                0
            }
            Ok(n) => {
                unsafe { *out_count = n; }
                1
            }
            Err(()) => 2,
        }
    })
    .unwrap_or(0)
}

/// Returns non-zero bounding box (x0, y0, x1, y1 exclusive) of a Gray8 mask.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_mask_trim_bbox(
    w: usize,
    h: usize,
    mask: *const u8,
    stride: usize,
    out_bbox: *mut i32,
) -> i32 {
    if mask.is_null() || out_bbox.is_null() || valid_dims(w, h, 134_217_728).is_none() || !check_stride(w, 1, stride) {
        return 0;
    }
    let Some(mlen) = buf_len(h, stride) else { return 0; };
    std::panic::catch_unwind(|| {
        let m = unsafe { slice::from_raw_parts(mask, mlen) };
        let (mut x0, mut y0, mut x1, mut y1) = (w, h, 0usize, 0usize);
        for y in 0..h {
            let row = &m[y * stride..y * stride + w];
            let Some(first) = row.iter().position(|&v| v != 0) else { continue; };
            let last = row.iter().rposition(|&v| v != 0).unwrap_or(first);
            if y < y0 { y0 = y; }
            if y + 1 > y1 { y1 = y + 1; }
            if first < x0 { x0 = first; }
            if last + 1 > x1 { x1 = last + 1; }
        }
        if x0 >= x1 || y0 >= y1 {
            return 0;
        }
        let dst = unsafe { slice::from_raw_parts_mut(out_bbox, 4) };
        dst[0] = x0 as i32;
        dst[1] = y0 as i32;
        dst[2] = x1 as i32;
        dst[3] = y1 as i32;
        1
    })
    .unwrap_or(0)
}

/// Returns 1 if any byte in the Gray8 mask is strictly between 0 and 255.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_mask_has_partial(
    w: usize,
    h: usize,
    mask: *const u8,
    stride: usize,
) -> i32 {
    if mask.is_null() || valid_dims(w, h, 134_217_728).is_none() || !check_stride(w, 1, stride) {
        return 0;
    }
    let Some(mlen) = buf_len(h, stride) else { return 0; };
    std::panic::catch_unwind(|| {
        let m = unsafe { slice::from_raw_parts(mask, mlen) };
        for y in 0..h {
            if m[y * stride..y * stride + w].iter().any(|&v| v > 0 && v < 255) {
                return 1;
            }
        }
        0
    })
    .unwrap_or(0)
}

/// Combines two Gray8 masks (`mode`: 0=add/max, 1=subtract/sat_sub, 2=intersect/min).
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_mask_combine(
    w: usize,
    h: usize,
    a: *const u8,
    a_stride: usize,
    b: *const u8,
    b_stride: usize,
    mode: i32,
    out: *mut u8,
    out_stride: usize,
) -> i32 {
    if a.is_null() || b.is_null() || out.is_null() || valid_dims(w, h, 134_217_728).is_none() {
        return 0;
    }
    if !check_stride(w, 1, a_stride) || !check_stride(w, 1, b_stride) || !check_stride(w, 1, out_stride) {
        return 0;
    }
    let (Some(alen), Some(blen), Some(olen)) = (buf_len(h, a_stride), buf_len(h, b_stride), buf_len(h, out_stride)) else {
        return 0;
    };
    std::panic::catch_unwind(|| {
        let sa = unsafe { slice::from_raw_parts(a, alen) };
        let sb = unsafe { slice::from_raw_parts(b, blen) };
        let so = unsafe { slice::from_raw_parts_mut(out, olen) };
        for y in 0..h {
            let ra = &sa[y * a_stride..y * a_stride + w];
            let rb = &sb[y * b_stride..y * b_stride + w];
            let ro = &mut so[y * out_stride..y * out_stride + w];
            match mode {
                0 => {
                    for x in 0..w { ro[x] = ra[x].max(rb[x]); }
                }
                1 => {
                    for x in 0..w { ro[x] = ra[x].saturating_sub(rb[x]); }
                }
                _ => {
                    for x in 0..w { ro[x] = ra[x].min(rb[x]); }
                }
            }
        }
        1
    })
    .unwrap_or(0)
}

/// Fills a white premultiplied ARGB32 patch from a Gray8 mask slice (all 4 bytes = mask value).
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_mask_to_premul_white(
    w: usize,
    h: usize,
    mask: *const u8,
    mask_stride: usize,
    out_rgba: *mut u8,
    out_stride: usize,
) -> i32 {
    if mask.is_null() || out_rgba.is_null() || valid_dims(w, h, 134_217_728).is_none() {
        return 0;
    }
    if !check_stride(w, 1, mask_stride) || !check_stride(w, 4, out_stride) {
        return 0;
    }
    let (Some(mlen), Some(olen)) = (buf_len(h, mask_stride), buf_len(h, out_stride)) else {
        return 0;
    };
    std::panic::catch_unwind(|| {
        let m = unsafe { slice::from_raw_parts(mask, mlen) };
        let o = unsafe { slice::from_raw_parts_mut(out_rgba, olen) };
        for y in 0..h {
            let rm = &m[y * mask_stride..y * mask_stride + w];
            let ro = &mut o[y * out_stride..y * out_stride + w * 4];
            for x in 0..w {
                let v = rm[x];
                let p = x * 4;
                ro[p] = v;
                ro[p + 1] = v;
                ro[p + 2] = v;
                ro[p + 3] = v;
            }
        }
        1
    })
    .unwrap_or(0)
}

/// Returns 1 if any pixel has alpha < 255, with early exit.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_has_transparent(
    w: usize,
    h: usize,
    buf: *const u8,
    stride: usize,
    bpp: usize,
    alpha_offset: usize,
) -> i32 {
    if buf.is_null() || bpp == 0 || alpha_offset >= bpp || valid_dims(w, h, 134_217_728).is_none() {
        return 0;
    }
    if !check_stride(w, bpp, stride) {
        return 0;
    }
    let Some(blen) = buf_len(h, stride) else { return 0; };
    std::panic::catch_unwind(|| {
        let data = unsafe { slice::from_raw_parts(buf, blen) };
        for y in 0..h {
            let row = y * stride;
            for x in 0..w {
                if data[row + x * bpp + alpha_offset] != 255 {
                    return 1;
                }
            }
        }
        0
    })
    .unwrap_or(0)
}

/// Linear blends `dst` toward `src` using alpha byte of `mask` (ARGB32_Premultiplied patch).
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_restore_blend_clip(
    w: usize,
    h: usize,
    dst: *mut u8,
    dst_stride: usize,
    src: *const u8,
    src_stride: usize,
    mask: *const u8,
    mask_stride: usize,
) -> i32 {
    if dst.is_null() || src.is_null() || mask.is_null() || valid_dims(w, h, 67_108_864).is_none() {
        return 0;
    }
    if !check_stride(w, 4, dst_stride) || !check_stride(w, 4, src_stride) || !check_stride(w, 4, mask_stride) {
        return 0;
    }
    let (Some(dlen), Some(slen), Some(mlen)) = (
        buf_len(h, dst_stride),
        buf_len(h, src_stride),
        buf_len(h, mask_stride),
    ) else {
        return 0;
    };
    std::panic::catch_unwind(|| {
        let d = unsafe { slice::from_raw_parts_mut(dst, dlen) };
        let s = unsafe { slice::from_raw_parts(src, slen) };
        let m = unsafe { slice::from_raw_parts(mask, mlen) };
        for y in 0..h {
            let dr = &mut d[y * dst_stride..y * dst_stride + w * 4];
            let sr = &s[y * src_stride..y * src_stride + w * 4];
            let mr = &m[y * mask_stride..y * mask_stride + w * 4];
            for x in 0..w {
                let p = x * 4;
                let k = mr[p + 3] as u16;
                if k == 0 {
                    continue;
                }
                let inv_k = 255 - k;
                for c in 0..4 {
                    dr[p + c] = ((dr[p + c] as u16 * inv_k + sr[p + c] as u16 * k + 127) / 255) as u8;
                }
            }
        }
        1
    })
    .unwrap_or(0)
}

/// 2D live-wire magnetic lasso using PhotoCraft 0.25.0 `magnetic::Tracer`.
/// Writes interleaved `[x, y, ...]` f64 coordinates into `out_xy` (capacity `max_pts * 2`).
/// Returns 1 on success (number of points in `*out_count`), 0 on failure/cancel.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_trace_live_wire(
    w: usize,
    h: usize,
    rgba: *const u8,
    stride: usize,
    ax: f64,
    ay: f64,
    bx: f64,
    by: f64,
    radius: f64,
    max_pts: usize,
    out_xy: *mut f64,
    out_count: *mut usize,
    stop: extern "C" fn() -> i32,
) -> i32 {
    if rgba.is_null() || out_xy.is_null() || out_count.is_null() || valid_dims(w, h, 134_217_728).is_none() {
        return 0;
    }
    if !check_stride(w, 4, stride) || max_pts < 2 {
        return 0;
    }
    let Some(rlen) = buf_len(h, stride) else { return 0; };
    let Some(olen) = max_pts.checked_mul(2) else { return 0; };
    std::panic::catch_unwind(|| {
        if stop() != 0 {
            return 0;
        }
        let src = unsafe { slice::from_raw_parts(rgba, rlen) };
        let bounds = Rect::new(0, 0, w as i32, h as i32);
        let mut tracer = magnetic::Tracer::new(bounds);
        let settings = magnetic::Settings::new(radius.clamp(6.0, 48.0), 0.1);
        let mut fetch = |rect: Rect| -> Vec<[u8; 4]> {
            let rw = rect.width() as usize;
            let rh = rect.height() as usize;
            let mut out = vec![[0u8; 4]; rw * rh];
            for ly in 0..rh {
                let sy = (rect.y0 as usize + ly) * stride;
                let drow = ly * rw;
                for lx in 0..rw {
                    let p = sy + (rect.x0 as usize + lx) * 4;
                    out[drow + lx] = [src[p], src[p + 1], src[p + 2], src[p + 3]];
                }
            }
            out
        };
        let cancel = || stop() != 0;
        let Some(raw) = tracer.trace_cancellable(
            &mut fetch,
            [ax, ay],
            [bx, by],
            &[[ax, ay], [bx, by]],
            settings,
            &cancel,
        ) else {
            return 0;
        };
        if raw.is_empty() {
            return 0;
        }
        let mut pts = magnetic::simplify(&raw, 0.5);
        if pts.len() < 2 {
            pts = vec![[ax, ay], [bx, by]];
        }
        pts[0] = [ax, ay];
        if let Some(last) = pts.last_mut() {
            *last = [bx, by];
        }
        // Keep long straight spans subdivided (<= 12 px) so contours match prior RDP behavior.
        let mut dense: Vec<[f64; 2]> = Vec::with_capacity(pts.len());
        dense.push(pts[0]);
        for pair in pts.windows(2) {
            let [x0, y0] = pair[0];
            let [x1, y1] = pair[1];
            let d = (x1 - x0).hypot(y1 - y0);
            let segs = (d / 12.0).ceil() as usize;
            if segs > 1 {
                for s in 1..segs {
                    let t = s as f64 / segs as f64;
                    dense.push([x0 + (x1 - x0) * t, y0 + (y1 - y0) * t]);
                }
            }
            dense.push([x1, y1]);
        }
        pts = dense;
        if pts.len() > max_pts {
            pts.truncate(max_pts);
            pts[max_pts - 1] = [bx, by];
        }
        let dst = unsafe { slice::from_raw_parts_mut(out_xy, olen) };
        for (i, p) in pts.iter().enumerate() {
            dst[i * 2] = p[0];
            dst[i * 2 + 1] = p[1];
        }
        unsafe { *out_count = pts.len(); }
        1
    })
    .unwrap_or(0)
}

/// Closed/multi-point strip DP tracing (replaces trace_edges closed=True OpenCV path).
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_trace_loop(
    w: usize,
    h: usize,
    argb: *const u8,
    stride: usize,
    in_xy: *const f32,
    n_pts: usize,
    radius: i32,
    closed: i32,
    max_out: usize,
    out_xy: *mut f32,
    out_count: *mut usize,
    stop: extern "C" fn() -> i32,
) -> i32 {
    if argb.is_null() || in_xy.is_null() || out_xy.is_null() || out_count.is_null() {
        return 0;
    }
    if valid_dims(w, h, 134_217_728).is_none() || !check_stride(w, 4, stride) || n_pts < 2 || max_out < 2 {
        return 0;
    }
    let Some(alen) = buf_len(h, stride) else { return 0; };
    let (Some(ilen), Some(olen)) = (n_pts.checked_mul(2), max_out.checked_mul(2)) else {
        return 0;
    };
    std::panic::catch_unwind(|| {
        let src = unsafe { slice::from_raw_parts(argb, alen) };
        let flat = unsafe { slice::from_raw_parts(in_xy, ilen) };
        let pts: Vec<[f32; 2]> = flat.chunks_exact(2).map(|c| [c[0], c[1]]).collect();
        let cancel = || stop() != 0;
        let Some(res) = loop_trace::trace_loop_dp(w, h, src, stride, &pts, radius, closed != 0, &cancel) else {
            return 0;
        };
        if res.is_empty() {
            unsafe { *out_count = 0; }
            return 0;
        }
        let count = res.len().min(max_out);
        let dst = unsafe { slice::from_raw_parts_mut(out_xy, olen) };
        for i in 0..count {
            dst[i * 2] = res[i][0];
            dst[i * 2 + 1] = res[i][1];
        }
        unsafe { *out_count = count; }
        1
    })
    .unwrap_or(0)
}

/// Attracts a lasso sample point to a nearby contrast edge.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_snap_to_edge(
    w: usize,
    h: usize,
    rgba: *const u8,
    stride: usize,
    px: f64,
    py: f64,
    radius: i32,
    out_x: *mut f64,
    out_y: *mut f64,
) -> i32 {
    if rgba.is_null() || out_x.is_null() || out_y.is_null() || valid_dims(w, h, 134_217_728).is_none() {
        return 0;
    }
    if !check_stride(w, 4, stride) {
        return 0;
    }
    let Some(rlen) = buf_len(h, stride) else { return 0; };
    std::panic::catch_unwind(|| {
        let src = unsafe { slice::from_raw_parts(rgba, rlen) };
        let (rx, ry) = loop_trace::snap_to_edge_rgba(w, h, src, stride, px, py, radius);
        unsafe {
            *out_x = rx;
            *out_y = ry;
        }
        1
    })
    .unwrap_or(0)
}

/// C-compatible parameters for silven_render_aurora.
#[repr(C)]
pub struct CAuroraParams {
    pub bg: [f32; 3],
    pub c1: [f32; 3],
    pub c2: [f32; 3],
    pub c3: [f32; 3],
    pub hi: [f32; 3],
    pub motif: i32,
    pub field_kind: i32,
    pub flip_x: i32,
    pub flip_y: i32,
    pub phase: f32,
    pub cx0: f32,
    pub cy0: f32,
    pub ox: f32,
    pub oy: f32,
    pub sr: f32,
    pub light_ang: f32,
    pub tilt: f32,
    pub folds: f32,
    pub ang: f32,
    pub freq: f32,
    pub bands: i32,
    pub arms: i32,
    pub twist: f32,
    pub blobs: [[f32; 4]; 4],
}

/// Renders an n×n RGB32 (BGRA) procedural aurora light field.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_render_aurora(
    n: usize,
    params: *const CAuroraParams,
    out_bgra: *mut u8,
) -> i32 {
    if params.is_null() || out_bgra.is_null() || n == 0 || n > 1024 {
        return 0;
    }
    std::panic::catch_unwind(|| {
        let cp = unsafe { &*params };
        let p = aurora::AuroraParams {
            bg: cp.bg,
            c1: cp.c1,
            c2: cp.c2,
            c3: cp.c3,
            hi: cp.hi,
            motif: cp.motif,
            field_kind: cp.field_kind,
            flip_x: cp.flip_x != 0,
            flip_y: cp.flip_y != 0,
            phase: cp.phase,
            cx0: cp.cx0,
            cy0: cp.cy0,
            ox: cp.ox,
            oy: cp.oy,
            sr: cp.sr,
            light_ang: cp.light_ang,
            tilt: cp.tilt,
            folds: cp.folds,
            ang: cp.ang,
            freq: cp.freq,
            bands: cp.bands.clamp(1, 8),
            arms: cp.arms.clamp(1, 8),
            twist: cp.twist,
            blobs: cp.blobs,
        };
        let out = unsafe { slice::from_raw_parts_mut(out_bgra, n * n * 4) };
        aurora::render_aurora_field(n, &p, out);
        1
    })
    .unwrap_or(0)
}

/// Applies coprime-tiled film grain in place on an RGB32 (BGRA) buffer.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_aurora_grain(
    side: usize,
    stride: usize,
    seed: u32,
    bgra: *mut u8,
) -> i32 {
    if bgra.is_null() || side == 0 || side > 2048 || !check_stride(side, 4, stride) {
        return 0;
    }
    let Some(blen) = buf_len(side, stride) else { return 0; };
    std::panic::catch_unwind(|| {
        let buf = unsafe { slice::from_raw_parts_mut(bgra, blen) };
        aurora::apply_aurora_grain(side, stride, seed, buf);
        1
    })
    .unwrap_or(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn never() -> bool { false }

    #[test]
    fn magic_erase_four_connected_and_padding() {
        let (w, h, stride) = (3usize, 3usize, 16usize);
        let mut buf = vec![0u8; h * stride];
        let set = |b: &mut [u8], x: usize, y: usize, c: [u8; 4]| {
            let p = y * stride + x * 4;
            b[p..p + 4].copy_from_slice(&c);
        };
        for y in 0..h {
            for x in 0..w { set(&mut buf, x, y, [0, 0, 255, 255]); }
        }
        set(&mut buf, 0, 0, [255, 0, 0, 255]);
        set(&mut buf, 1, 0, [255, 0, 0, 255]);
        set(&mut buf, 2, 1, [255, 0, 0, 255]); // diagonal only
        assert!(color_ops::magic_erase_rgba(w, h, &mut buf, stride, 0, 0, 0, &never));
        assert_eq!(buf[3], 0);
        assert_eq!(buf[4 + 3], 0);
        assert_eq!(&buf[stride + 8..stride + 12], &[255, 0, 0, 255]);
        assert_eq!(&buf[stride + 4..stride + 8], &[0, 0, 255, 255]);
    }

    #[test]
    fn color_mask_metrics_and_runs() {
        let (w, h) = (4usize, 2usize);
        let mut rgba = vec![0u8; w * h * 4];
        for i in 0..(w * h) {
            let c = if i < 4 { [100, 100, 100, 255] } else { [200, 200, 200, 255] };
            rgba[i * 4..(i + 1) * 4].copy_from_slice(&c);
        }
        let m = color_ops::compute_color_mask(
            w, h, &rgba, w * 4, 0, 0, 10.0, true, false,
            color_ops::METRIC_SPREAD, color_ops::RULE_WAND, color_ops::BOUND_AT_MOST,
            true, true, 1, None, &never,
        ).unwrap();
        assert_eq!(&m[0..4], &[255, 255, 255, 255]);
        assert_eq!(&m[4..8], &[0, 0, 0, 0]);
        let mut runs = [0i32; 16];
        let count = color_ops::mask_to_runs(w, h, &m, w, 128, 4, &mut runs, &never).unwrap();
        assert_eq!(count, 1);
        assert_eq!(&runs[0..4], &[0, 0, 4, 1]);
    }

    #[test]
    fn selection_outline_marks_border() {
        let (w, h) = (6usize, 6usize);
        let mut mask = vec![0u8; w * h];
        for y in 2..4 {
            for x in 2..4 { mask[y * w + x] = 255; }
        }
        let mut out = vec![0u32; w * h];
        color_ops::selection_outline_from_mask(w, h, &mask, w, &mut out, w);
        assert_ne!(out[1 * w + 2], 0);
        assert_eq!(out[0], 0);
    }

    #[test]
    fn live_wire_traces_vertical_edge() {
        let (w, h) = (32usize, 32usize);
        let mut rgba = vec![0u8; w * h * 4];
        for y in 0..h {
            for x in 0..w {
                let v = if x < 16 { 20u8 } else { 230u8 };
                let p = (y * w + x) * 4;
                rgba[p..p + 4].copy_from_slice(&[v, v, v, 255]);
            }
        }
        let mut out = [0.0f64; 512];
        let mut count = 0usize;
        extern "C" fn stop() -> i32 { 0 }
        let ok = unsafe {
            silven_trace_live_wire(w, h, rgba.as_ptr(), w * 4, 16.0, 2.0, 16.0, 29.0, 12.0, 256, out.as_mut_ptr(), &mut count, stop)
        };
        assert_eq!(ok, 1);
        assert!(count >= 2);
        for i in 0..count {
            assert!((out[i * 2] - 16.0).abs() < 2.0, "x={}", out[i * 2]);
        }
    }

    #[test]
    fn aurora_renders_non_empty_dark_field() {
        let n = 64usize;
        let cp = CAuroraParams {
            bg: [0.04, 0.05, 0.08],
            c1: [0.1, 0.3, 0.6],
            c2: [0.4, 0.2, 0.7],
            c3: [0.1, 0.6, 0.5],
            hi: [0.8, 0.7, 0.9],
            motif: 0,
            field_kind: 1,
            flip_x: 0,
            flip_y: 0,
            phase: 0.4,
            cx0: 0.5,
            cy0: 0.4,
            ox: 0.5,
            oy: 0.5,
            sr: 0.26,
            light_ang: 0.7,
            tilt: 0.1,
            folds: 5.5,
            ang: 0.2,
            freq: 4.5,
            bands: 2,
            arms: 3,
            twist: 5.0,
            blobs: [[0.3, 0.4, 0.35, 0.35], [0.7, 0.5, 0.3, 0.3], [0.5, 0.7, 0.25, 0.25], [0.4, 0.3, 0.2, 0.2]],
        };
        let mut out = vec![0u8; n * n * 4];
        assert_eq!(unsafe { silven_render_aurora(n, &cp, out.as_mut_ptr()) }, 1);
        assert!(out.chunks_exact(4).all(|px| px[3] == 255));
        let mean = out.chunks_exact(4).map(|px| (px[0] as f64 + px[1] as f64 + px[2] as f64) / 3.0).sum::<f64>() / (n * n) as f64;
        assert!(mean > 5.0 && mean < 180.0, "mean={mean}");
    }
}
