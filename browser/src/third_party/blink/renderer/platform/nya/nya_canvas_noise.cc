// Copyright 2026 Nya Browser
// Use of this source code is governed by a BSD-style license.

#include "third_party/blink/renderer/platform/nya/nya_canvas_noise.h"

#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <optional>
#include <utility>

#include "cc/paint/paint_image.h"
#include "third_party/blink/renderer/platform/graphics/static_bitmap_image.h"
#include "third_party/blink/renderer/platform/graphics/unaccelerated_static_bitmap_image.h"
#include "third_party/blink/renderer/platform/nya/nya_farbling.h"
#include "third_party/skia/include/core/SkBitmap.h"
#include "third_party/skia/include/core/SkImage.h"
#include "third_party/skia/include/core/SkImageInfo.h"
#include "third_party/skia/include/core/SkPixmap.h"

namespace nya {
namespace {

// Past this many rects the region collapses to their bounds.
constexpr size_t kMaxRects = 32;
constexpr uint64_t kCanvasSalt = 0x63616e7661734e59ULL;

uint64_t Mix(uint64_t x) {
  x ^= x >> 30;
  x *= 0xbf58476d1ce4e5b9ULL;
  x ^= x >> 27;
  x *= 0x94d049bb133111ebULL;
  x ^= x >> 31;
  return x;
}

const std::optional<uint64_t>& CanvasSeed() {
  static const std::optional<uint64_t> seed = []() -> std::optional<uint64_t> {
    const std::optional<uint64_t> farbling = FarblingSeed();
    if (!farbling) {
      return std::nullopt;
    }
    return Mix(*farbling ^ kCanvasSalt);
  }();
  return seed;
}

// Byte offsets of the channels in a 32-bit pixel.
struct Layout {
  int r;
  int g;
  int b;
  int a;
};

std::optional<Layout> LayoutOf(const SkImageInfo& info) {
  if (info.alphaType() != kPremul_SkAlphaType &&
      info.alphaType() != kOpaque_SkAlphaType) {
    return std::nullopt;
  }
  switch (info.colorType()) {
    case kRGBA_8888_SkColorType:
      return Layout{0, 1, 2, 3};
    case kBGRA_8888_SkColorType:
      return Layout{2, 1, 0, 3};
    default:
      return std::nullopt;
  }
}

// RGBA regardless of the memory order, so both backings hash alike.
uint32_t Canonical(uint32_t word, const Layout& layout) {
  uint8_t c[4];
  std::memcpy(c, &word, sizeof(c));
  return static_cast<uint32_t>(c[layout.r]) << 24 |
         static_cast<uint32_t>(c[layout.g]) << 16 |
         static_cast<uint32_t>(c[layout.b]) << 8 | c[layout.a];
}

// True when `p` lies strictly inside the segment from `a` to `b`, within
// 8-bit rounding: a blend of the two, as anti-aliasing produces.
bool IsBlend(const uint8_t* p, const uint8_t* a, const uint8_t* b) {
  int dd = 0;
  int dp = 0;
  for (int i = 0; i < 4; ++i) {
    const int d = b[i] - a[i];
    dd += d * d;
    dp += (p[i] - a[i]) * d;
  }
  if (dp <= 0 || dp >= dd) {
    return false;
  }
  const double t = static_cast<double>(dp) / dd;
  for (int i = 0; i < 4; ++i) {
    if (std::abs(a[i] + t * (b[i] - a[i]) - p[i]) > 1.5) {
      return false;
    }
  }
  return true;
}

// One step from `p` towards `n`: the channel that differs most moves by one,
// the others by their rounded share of it.
std::optional<uint32_t> StepTowards(const uint8_t* p,
                                    const uint8_t* n,
                                    const Layout& layout) {
  int max_diff = 0;
  for (int i = 0; i < 4; ++i) {
    max_diff = std::max(max_diff, std::abs(n[i] - p[i]));
  }
  if (!max_diff) {
    return std::nullopt;
  }
  uint8_t out[4];
  for (int i = 0; i < 4; ++i) {
    const int diff = n[i] - p[i];
    int step = 0;
    if (2 * std::abs(diff) >= max_diff) {
      step = diff > 0 ? 1 : -1;
    }
    out[i] = static_cast<uint8_t>(p[i] + step);
  }
  const uint8_t alpha = out[layout.a];
  if (!alpha) {
    return std::nullopt;
  }
  out[layout.r] = std::min(out[layout.r], alpha);
  out[layout.g] = std::min(out[layout.g], alpha);
  out[layout.b] = std::min(out[layout.b], alpha);
  uint32_t result;
  std::memcpy(&result, out, sizeof(result));
  return result;
}

struct Change {
  int x;
  int y;
  uint32_t pixel;
};

// `pixmap` holds the canvas pixels of `pixmap_rect`, which must cover
// `target` outset by one pixel within the canvas. Decisions read the
// unmodified pixels only.
std::vector<Change> ComputeNoise(const SkPixmap& pixmap,
                                 const gfx::Rect& pixmap_rect,
                                 const gfx::Size& canvas_size,
                                 gfx::Rect target,
                                 const CanvasNoiseRegion& region,
                                 uint64_t seed,
                                 const Layout& layout) {
  std::vector<Change> changes;
  // Pixels on the canvas edge have a neighbour outside, which counts as
  // equal, so they never qualify.
  target.Intersect(gfx::Rect(1, 1, canvas_size.width() - 2,
                             canvas_size.height() - 2));
  if (target.IsEmpty()) {
    return changes;
  }
  const int ox = pixmap_rect.x();
  const int oy = pixmap_rect.y();
  auto at = [&](int x, int y) { return *pixmap.addr32(x - ox, y - oy); };

  std::vector<std::pair<int, int>> spans;
  for (int y = target.y(); y < target.bottom(); ++y) {
    spans.clear();
    for (const gfx::Rect& r : region.rects()) {
      if (y < r.y() || y >= r.bottom()) {
        continue;
      }
      const int x0 = std::max(r.x(), target.x());
      const int x1 = std::min(r.right(), target.right());
      if (x0 < x1) {
        spans.emplace_back(x0, x1);
      }
    }
    if (spans.empty()) {
      continue;
    }
    std::sort(spans.begin(), spans.end());
    int next = spans.front().first;
    for (const auto& [begin, end] : spans) {
      for (int x = std::max(begin, next); x < end; ++x) {
        const uint32_t c = at(x, y);
        if (!(Canonical(c, layout) & 0xff)) {
          continue;
        }
        const uint32_t around[4] = {at(x - 1, y), at(x + 1, y), at(x, y - 1),
                                    at(x, y + 1)};
        if (c == around[0] || c == around[1] || c == around[2] ||
            c == around[3]) {
          continue;
        }
        uint64_t h = Mix(seed ^ Canonical(c, layout));
        h = Mix(h ^ (static_cast<uint64_t>(Canonical(around[0], layout)) << 32 |
                     Canonical(around[1], layout)));
        h = Mix(h ^ (static_cast<uint64_t>(Canonical(around[2], layout)) << 32 |
                     Canonical(around[3], layout)));
        if (h & 7) {
          continue;
        }
        // Opposite neighbours first: they straddle an edge.
        static constexpr int kPairs[6][2] = {{0, 1}, {2, 3}, {0, 2},
                                             {0, 3}, {1, 2}, {1, 3}};
        uint8_t p[4];
        uint8_t n[4][4];
        std::memcpy(p, &c, sizeof(p));
        for (int i = 0; i < 4; ++i) {
          std::memcpy(n[i], &around[i], sizeof(n[i]));
        }
        const int first = static_cast<int>((h >> 3) % 6);
        for (int k = 0; k < 6; ++k) {
          const int* pair = kPairs[(first + k) % 6];
          if (!IsBlend(p, n[pair[0]], n[pair[1]])) {
            continue;
          }
          if (std::optional<uint32_t> pixel =
                  StepTowards(p, n[pair[(h >> 6) & 1]], layout)) {
            changes.push_back({x, y, *pixel});
          }
          break;
        }
      }
      next = std::max(next, end);
    }
  }
  return changes;
}

}  // namespace

bool CanvasNoiseEnabled() {
  return CanvasSeed().has_value();
}

CanvasNoiseRegion::CanvasNoiseRegion() = default;
CanvasNoiseRegion::~CanvasNoiseRegion() = default;

void CanvasNoiseRegion::Add(const gfx::Rect& rect) {
  if (rect.IsEmpty()) {
    return;
  }
  for (const gfx::Rect& r : rects_) {
    if (r.Contains(rect)) {
      return;
    }
  }
  std::erase_if(rects_, [&](const gfx::Rect& r) { return rect.Contains(r); });
  rects_.push_back(rect);
  Compact();
}

void CanvasNoiseRegion::Subtract(const gfx::Rect& cut) {
  if (cut.IsEmpty() || rects_.empty()) {
    return;
  }
  std::vector<gfx::Rect> out;
  for (const gfx::Rect& r : rects_) {
    if (!r.Intersects(cut)) {
      out.push_back(r);
      continue;
    }
    if (cut.Contains(r)) {
      continue;
    }
    if (cut.y() > r.y()) {
      out.emplace_back(r.x(), r.y(), r.width(), cut.y() - r.y());
    }
    if (cut.bottom() < r.bottom()) {
      out.emplace_back(r.x(), cut.bottom(), r.width(),
                       r.bottom() - cut.bottom());
    }
    const int top = std::max(r.y(), cut.y());
    const int bottom = std::min(r.bottom(), cut.bottom());
    if (cut.x() > r.x()) {
      out.emplace_back(r.x(), top, cut.x() - r.x(), bottom - top);
    }
    if (cut.right() < r.right()) {
      out.emplace_back(cut.right(), top, r.right() - cut.right(),
                       bottom - top);
    }
  }
  rects_ = std::move(out);
  Compact();
}

bool CanvasNoiseRegion::Intersects(const gfx::Rect& rect) const {
  return std::any_of(rects_.begin(), rects_.end(), [&](const gfx::Rect& r) {
    return r.Intersects(rect);
  });
}

void CanvasNoiseRegion::Compact() {
  if (rects_.size() <= kMaxRects) {
    return;
  }
  gfx::Rect bounds;
  for (const gfx::Rect& r : rects_) {
    bounds.Union(r);
  }
  rects_.assign(1, bounds);
}

scoped_refptr<blink::StaticBitmapImage> ApplyCanvasNoise(
    scoped_refptr<blink::StaticBitmapImage> image,
    const CanvasNoiseRegion& region) {
  const std::optional<uint64_t>& seed = CanvasSeed();
  if (!seed || !image || region.rects().empty()) {
    return image;
  }
  cc::PaintImage paint_image = image->PaintImageForCurrentFrame();
  const SkImageInfo info = paint_image.GetSkImageInfo();
  const std::optional<Layout> layout = LayoutOf(info);
  const gfx::Rect bounds(info.width(), info.height());
  if (!layout || !region.Intersects(bounds)) {
    return image;
  }
  SkBitmap bitmap;
  if (!bitmap.tryAllocPixels(info) ||
      !paint_image.readPixels(info, bitmap.getPixels(), bitmap.rowBytes(), 0,
                              0)) {
    return image;
  }
  const std::vector<Change> changes =
      ComputeNoise(bitmap.pixmap(), bounds, bounds.size(), bounds, region,
                   *seed, *layout);
  if (changes.empty()) {
    return image;
  }
  for (const Change& change : changes) {
    *bitmap.getAddr32(change.x, change.y) = change.pixel;
  }
  bitmap.setImmutable();
  scoped_refptr<blink::StaticBitmapImage> noised =
      blink::UnacceleratedStaticBitmapImage::Create(bitmap.asImage(),
                                                    image->Orientation());
  noised->SetOriginClean(image->OriginClean());
  return noised;
}

void ApplyCanvasNoise(blink::StaticBitmapImage& image,
                      const CanvasNoiseRegion& region,
                      const gfx::Rect& dst_rect,
                      const SkPixmap& dst) {
  const std::optional<uint64_t>& seed = CanvasSeed();
  if (!seed || region.rects().empty()) {
    return;
  }
  cc::PaintImage paint_image = image.PaintImageForCurrentFrame();
  const SkImageInfo info = paint_image.GetSkImageInfo();
  const std::optional<Layout> layout = LayoutOf(info);
  if (!layout) {
    return;
  }
  const gfx::Size size(info.width(), info.height());
  gfx::Rect target = dst_rect;
  target.Intersect(gfx::Rect(size));
  if (target.IsEmpty() || !region.Intersects(target)) {
    return;
  }
  gfx::Rect source = target;
  source.Outset(1);
  source.Intersect(gfx::Rect(size));
  const SkImageInfo source_info =
      info.makeWH(source.width(), source.height());
  SkBitmap bitmap;
  if (!bitmap.tryAllocPixels(source_info) ||
      !paint_image.readPixels(source_info, bitmap.getPixels(),
                              bitmap.rowBytes(), source.x(), source.y())) {
    return;
  }
  const std::vector<Change> changes = ComputeNoise(
      bitmap.pixmap(), source, size, target, region, *seed, *layout);
  const SkImageInfo pixel_info = info.makeWH(1, 1);
  const SkImageInfo dst_pixel_info = dst.info().makeWH(1, 1);
  for (const Change& change : changes) {
    const SkPixmap pixel(pixel_info, &change.pixel, sizeof(change.pixel));
    pixel.readPixels(dst_pixel_info,
                     dst.writable_addr(change.x - dst_rect.x(),
                                       change.y - dst_rect.y()),
                     dst.rowBytes());
  }
}

}  // namespace nya
