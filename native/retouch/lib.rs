// PhotoCraft 0.25.0 Remove Tool, MIT. See silven/assets/PhotoCraft-LICENSE.txt.
// The upstream serial code path runs on Silven's background worker.
#![allow(dead_code)]
extern crate self as photocraft_raster;
mod interrupt;
pub use interrupt::{Cancelled, Interrupt};
mod inpaint;
mod photo_util;
mod peel_frontier;
mod nonlocal;
mod square_dilate;
mod poisson;
mod remove;

/// Caller owns tightly packed RGBA8 and mask buffers of w*h pixels.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_heal(
    w: usize, h: usize, rgba: *mut u8, mask: *const u8, stop: extern "C" fn() -> i32,
) -> i32 {
    if rgba.is_null() || mask.is_null() || w == 0 || h == 0 || w > 65536 || h > 65536 {
        return 0;
    }
    let Some(px_count) = w.checked_mul(h) else { return 0; };
    if px_count > 4_194_304 {
        return 0;
    }
    std::panic::catch_unwind(|| {
        let pixels = unsafe { std::slice::from_raw_parts_mut(rgba, px_count * 4) };
        let brush = unsafe { std::slice::from_raw_parts(mask, px_count) };
        let selected: Vec<bool> = brush.iter().map(|&v| v >= 128).collect();
        let hole = remove::dilate(w, h, &selected, 2);
        if !hole.iter().zip(pixels.chunks_exact(4)).any(|(&hit, p)| !hit && p[3] != 0) {
            return 0;
        }
        let input: Vec<f32> = pixels.iter().map(|&x| x as f32 / 255.).collect();
        let cancel = || stop() != 0;
        let ctl = Interrupt::cancel_only(&cancel);
        let Ok(out) = remove::remove_with(w, h, 4, &input, &hole, 0x0052_e30e, &ctl) else { return 0 };
        for (i, dst) in pixels.chunks_exact_mut(4).enumerate() {
            if hole[i] {
                for c in 0..4 {
                    dst[c] = (out[4 * i + c] * 255.).round().clamp(0.0, 255.0) as u8;
                }
            }
        }
        1
    }).unwrap_or(0)
}

/// Low-memory harmonic fill fallback for oversized windows (> 4 MP), replacing OpenCV inpaint.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn silven_heal_membrane(
    w: usize, h: usize, rgba: *mut u8, mask: *const u8, stop: extern "C" fn() -> i32,
) -> i32 {
    if rgba.is_null() || mask.is_null() || w == 0 || h == 0 || w > 65536 || h > 65536 {
        return 0;
    }
    let Some(px_count) = w.checked_mul(h) else { return 0; };
    if px_count > 67_108_864 {
        return 0;
    }
    std::panic::catch_unwind(|| {
        let pixels = unsafe { std::slice::from_raw_parts_mut(rgba, px_count * 4) };
        let brush = unsafe { std::slice::from_raw_parts(mask, px_count) };
        let hole: Vec<bool> = brush.iter().map(|&v| v >= 128).collect();
        if !hole.iter().zip(pixels.chunks_exact(4)).any(|(&hit, p)| !hit && p[3] != 0) {
            return 0;
        }
        let input: Vec<f32> = pixels.iter().map(|&x| x as f32 / 255.).collect();
        let cancel = || stop() != 0;
        let ctl = Interrupt::cancel_only(&cancel);
        let Ok(out) = poisson::membrane_fill_with(w, h, 4, &input, &hole, &ctl) else { return 0 };
        for (i, dst) in pixels.chunks_exact_mut(4).enumerate() {
            if hole[i] {
                for c in 0..4 {
                    dst[c] = (out[4 * i + c] * 255.).round().clamp(0.0, 255.0) as u8;
                }
            }
        }
        1
    }).unwrap_or(0)
}
