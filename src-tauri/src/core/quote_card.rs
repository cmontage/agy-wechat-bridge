use crate::core::runtime_paths;
use ab_glyph::{Font, FontRef, PxScale, ScaleFont};
use image::{imageops::FilterType, DynamicImage, GenericImageView, ImageBuffer, Rgba, RgbaImage};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

const FONT_CANDIDATES: &[&str] = &[
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\Deng.ttf",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/wenquanyi/wqy-microhei/wqy-microhei.ttc",
];

fn load_system_font_bytes() -> Option<Vec<u8>> {
    for path in FONT_CANDIDATES {
        if Path::new(path).exists() {
            if let Ok(bytes) = fs::read(path) {
                return Some(bytes);
            }
        }
    }
    None
}

fn measure_text_width(font: &FontRef<'_>, scale: PxScale, text: &str) -> f32 {
    let scaled = font.as_scaled(scale);
    let mut w = 0.0f32;
    let mut prev = None;
    for ch in text.chars() {
        let gid = font.glyph_id(ch);
        if let Some(p) = prev {
            w += scaled.kern(p, gid);
        }
        w += scaled.h_advance(gid);
        prev = Some(gid);
    }
    w
}

fn wrap_text(font: &FontRef<'_>, scale: PxScale, text: &str, max_width: f32) -> Vec<String> {
    let mut lines = Vec::new();
    for para in text.lines() {
        if para.is_empty() {
            if !lines.is_empty() {
                lines.push(String::new());
            }
            continue;
        }
        let mut cur = String::new();
        for ch in para.chars() {
            let mut cand = cur.clone();
            cand.push(ch);
            if !cur.is_empty() && measure_text_width(font, scale, &cand) > max_width {
                lines.push(cur);
                cur = ch.to_string();
            } else {
                cur = cand;
            }
        }
        if !cur.is_empty() {
            lines.push(cur);
        }
    }
    if lines.is_empty() {
        lines.push(String::new());
    }
    lines
}

fn draw_text_rgba(
    canvas: &mut RgbaImage,
    font: &FontRef<'_>,
    scale: PxScale,
    x: f32,
    y_top: f32,
    text: &str,
    color: [u8; 4],
) {
    let scaled = font.as_scaled(scale);
    let baseline = y_top + scaled.ascent();
    let mut caret_x = x;
    let mut prev = None;
    let (cw, ch_img) = canvas.dimensions();

    for ch in text.chars() {
        let gid = font.glyph_id(ch);
        if let Some(p) = prev {
            caret_x += scaled.kern(p, gid);
        }
        let glyph = gid.with_scale_and_position(scale, ab_glyph::point(caret_x, baseline));
        if let Some(outlined) = font.outline_glyph(glyph) {
            let bounds = outlined.px_bounds();
            outlined.draw(|gx, gy, cov| {
                let px = bounds.min.x as i32 + gx as i32;
                let py = bounds.min.y as i32 + gy as i32;
                if px >= 0 && py >= 0 && (px as u32) < cw && (py as u32) < ch_img {
                    let a = (cov * (color[3] as f32 / 255.0)).clamp(0.0, 1.0);
                    if a > 0.01 {
                        let dst = canvas.get_pixel_mut(px as u32, py as u32);
                        let inv = 1.0 - a;
                        dst[0] = (color[0] as f32 * a + dst[0] as f32 * inv).round() as u8;
                        dst[1] = (color[1] as f32 * a + dst[1] as f32 * inv).round() as u8;
                        dst[2] = (color[2] as f32 * a + dst[2] as f32 * inv).round() as u8;
                        dst[3] = 255;
                    }
                }
            });
        }
        caret_x += scaled.h_advance(gid);
        prev = Some(gid);
    }
}

fn smoothstep(t: f32) -> f32 {
    let c = t.clamp(0.0, 1.0);
    c * c * (3.0 - 2.0 * c)
}

fn build_fallback_avatar(size: u32, nickname: &str, font: Option<&FontRef<'_>>) -> RgbaImage {
    let mut img = ImageBuffer::from_fn(size, size, |_x, y| {
        let t = (y as f32 / (size.saturating_sub(1).max(1) as f32)) - 0.45;
        let shade = (28.0 + 20.0 * (1.0 - t.abs())).round().clamp(0.0, 255.0) as u8;
        Rgba([shade, shade.saturating_add(4), shade.saturating_add(12), 255])
    });
    if let Some(f) = font {
        let initial: String = nickname.trim().chars().take(1).collect();
        let initial = if initial.is_empty() {
            "友".to_string()
        } else {
            initial.to_uppercase()
        };
        let scale = PxScale::from((size as f32) * 0.42);
        let tw = measure_text_width(f, scale, &initial);
        let x = ((size as f32) - tw) / 2.0;
        let y = (size as f32) * 0.25;
        draw_text_rgba(&mut img, f, scale, x, y, &initial, [210, 216, 226, 255]);
    }
    img
}

fn apply_soft_edge_fade(avatar: &mut RgbaImage) {
    let (w, h) = avatar.dimensions();
    let right_fade_start = (w as f32 * 0.56).floor();
    let right_span = (w as f32 - right_fade_start).max(1.0);
    let edge_v = (h as f32 * 0.14).max(1.0);
    let edge_l = (w as f32 * 0.06).max(1.0);

    for y in 0..h {
        let fy = if (y as f32) < edge_v {
            smoothstep(y as f32 / edge_v)
        } else if y >= h.saturating_sub(edge_v as u32) {
            smoothstep((h.saturating_sub(1).saturating_sub(y)) as f32 / edge_v)
        } else {
            1.0
        };
        for x in 0..w {
            let fx = if (x as f32) >= right_fade_start {
                smoothstep((w.saturating_sub(1).saturating_sub(x)) as f32 / right_span)
            } else if (x as f32) < edge_l {
                smoothstep(x as f32 / edge_l)
            } else {
                1.0
            };
            let px = avatar.get_pixel_mut(x, y);
            px[3] = (255.0 * fx * fy).round() as u8;
        }
    }
}

pub fn render_quote_card(
    quote_text: &str,
    nickname: &str,
    avatar_path: Option<&Path>,
    output_path: Option<&Path>,
) -> anyhow::Result<PathBuf> {
    let clean_quote = quote_text.trim();
    let formatted_quote = if (clean_quote.starts_with('『') && clean_quote.ends_with('』'))
        || (clean_quote.starts_with('「') && clean_quote.ends_with('」'))
    {
        clean_quote.to_string()
    } else {
        format!("『{}』", clean_quote)
    };

    let raw_nick = nickname.trim();
    let clean_nick = if raw_nick.is_empty() {
        "群友".to_string()
    } else if raw_nick.chars().count() > 22 {
        let prefix: String = raw_nick.chars().take(21).collect();
        format!("{}…", prefix)
    } else {
        raw_nick.to_string()
    };

    let width: u32 = 900;
    let base_height: u32 = 560;
    let avatar_x: u32 = 18;
    let avatar_size: u32 = 250;
    let pad_left: u32 = avatar_x + avatar_size + 14;
    let pad_right: u32 = 54;
    let text_max_w = (width - pad_left - pad_right) as f32;

    let font_bytes = load_system_font_bytes();
    let font_ref = font_bytes
        .as_deref()
        .and_then(|b| FontRef::try_from_slice(b).ok());

    let mut chosen_sz: f32 = 42.0;
    let mut chosen_lines: Vec<String> = vec![formatted_quote.clone()];
    let mut line_h: u32 = (42.0 * 1.45) as u32;

    if let Some(ref f) = font_ref {
        for &sz in &[56.0f32, 48.0, 42.0, 36.0, 32.0, 28.0] {
            let sc = PxScale::from(sz);
            let single = wrap_text(f, sc, &formatted_quote, text_max_w);
            let lines = if single.len() == 1 {
                single
            } else {
                wrap_text(f, sc, &format!("\u{3000}\u{3000}{}", formatted_quote), text_max_w)
            };
            let lh = (sz * 1.45) as u32;
            let total_h = (lines.len() as u32) * lh;
            if total_h <= (base_height - 170) || sz <= 28.0 {
                chosen_sz = sz;
                chosen_lines = lines;
                line_h = lh;
                break;
            }
        }
    }

    let needed_h = (chosen_lines.len() as u32) * line_h + 180;
    let height = needed_h.max(base_height).min(960);

    let mut canvas: RgbaImage = ImageBuffer::from_pixel(width, height, Rgba([0, 0, 0, 255]));

    let loaded_avatar = avatar_path.and_then(|p| {
        if p.exists() {
            image::open(p).ok().map(|img| {
                let (iw, ih) = img.dimensions();
                let side = iw.min(ih).max(1);
                let cx = (iw - side) / 2;
                let cy = (ih - side) / 2;
                let cropped = DynamicImage::ImageRgba8(img.crop_imm(cx, cy, side, side).to_rgba8());
                cropped
                    .resize_exact(avatar_size, avatar_size, FilterType::Lanczos3)
                    .to_rgba8()
            })
        } else {
            None
        }
    });

    let mut avatar_img = loaded_avatar
        .unwrap_or_else(|| build_fallback_avatar(avatar_size, &clean_nick, font_ref.as_ref()));
    apply_soft_edge_fade(&mut avatar_img);

    let avatar_y = ((height.saturating_sub(avatar_size)) / 2)
        .saturating_sub(10)
        .max(24);
    for ay in 0..avatar_size {
        for ax in 0..avatar_size {
            let src = avatar_img.get_pixel(ax, ay);
            let a = src[3] as f32 / 255.0;
            if a > 0.0 {
                let dst = canvas.get_pixel_mut(avatar_x + ax, avatar_y + ay);
                let inv = 1.0 - a;
                dst[0] = (src[0] as f32 * a + dst[0] as f32 * inv).round() as u8;
                dst[1] = (src[1] as f32 * a + dst[1] as f32 * inv).round() as u8;
                dst[2] = (src[2] as f32 * a + dst[2] as f32 * inv).round() as u8;
            }
        }
    }

    if let Some(ref f) = font_ref {
        let sc = PxScale::from(chosen_sz);
        let quote_block_h = (chosen_lines.len() as u32) * line_h;
        let top_zone_top = 52u32;
        let top_zone_bottom = height - 112;
        let y_start =
            top_zone_top + top_zone_bottom.saturating_sub(top_zone_top + quote_block_h) / 2;
        let is_single = chosen_lines.len() == 1;
        for (idx, line) in chosen_lines.iter().enumerate() {
            let y = (y_start + (idx as u32) * line_h) as f32;
            let x = if is_single {
                let lw = measure_text_width(f, sc, line);
                (pad_left as f32) + ((text_max_w - lw) / 2.0).max(0.0)
            } else {
                pad_left as f32
            };
            draw_text_rgba(&mut canvas, f, sc, x, y, line, [255, 255, 255, 255]);
        }

        let attr_text = format!("— {}", clean_nick);
        let attr_sc = PxScale::from(32.0);
        let attr_w = measure_text_width(f, attr_sc, &attr_text);
        let attr_x = ((width - pad_right) as f32 - attr_w).max(pad_left as f32);
        let attr_y = (height - 82) as f32;
        draw_text_rgba(
            &mut canvas,
            f,
            attr_sc,
            attr_x,
            attr_y,
            &attr_text,
            [230, 230, 230, 255],
        );
    }

    let out_path = match output_path {
        Some(p) => {
            if let Some(parent) = p.parent() {
                let _ = fs::create_dir_all(parent);
            }
            p.to_path_buf()
        }
        None => {
            let dir = std::env::temp_dir().join("agy_quote_cards");
            let _ = fs::create_dir_all(&dir);
            let ms = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|d| d.as_millis())
                .unwrap_or(0);
            dir.join(format!("quote_{}.png", ms))
        }
    };

    let _ = runtime_paths::get_tags_img_dir();
    DynamicImage::ImageRgba8(canvas)
        .to_rgb8()
        .save_with_format(&out_path, image::ImageFormat::Png)?;
    Ok(out_path)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_render_quote_card_png() {
        let tmp = tempfile::tempdir().unwrap();
        let out = tmp.path().join("card.png");
        let saved = render_quote_card("别几把复读了", "贴吧老哥", None, Some(&out)).unwrap();
        assert!(saved.exists());
        assert!(fs::metadata(saved).unwrap().len() > 500);
    }
}
