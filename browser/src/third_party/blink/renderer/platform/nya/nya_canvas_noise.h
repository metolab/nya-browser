// Copyright 2026 Nya Browser
// Use of this source code is governed by a BSD-style license.

#ifndef THIRD_PARTY_BLINK_RENDERER_PLATFORM_NYA_NYA_CANVAS_NOISE_H_
#define THIRD_PARTY_BLINK_RENDERER_PLATFORM_NYA_NYA_CANVAS_NOISE_H_

#include <vector>

#include "base/memory/scoped_refptr.h"
#include "third_party/blink/renderer/platform/platform_export.h"
#include "ui/gfx/geometry/rect.h"

class SkPixmap;

namespace blink {
class StaticBitmapImage;
}  // namespace blink

namespace nya {

// Canvas 2D readback noise. Only pixels inside a region that text, paths or
// resampled images were drawn to are eligible, and of those only the ones
// that differ from all four neighbours and are a blend of two of them, i.e.
// anti-aliasing. A chosen pixel takes one step towards one of the two, so it
// stays on that blend (grey text stays grey). Choice and step depend only on
// the session seed and the pixel's neighbourhood: reads are stable,
// translation invariant and agree between getImageData, toDataURL, toBlob and
// the copies other APIs take (ImageBitmap, WebGL, WebGPU, VideoFrame). A 2D
// drawImage of a canvas carries the region over instead of baking the noise
// in, so the noise is applied once.
PLATFORM_EXPORT bool CanvasNoiseEnabled();

// Canvas pixel rects that may hold anti-aliased content.
class PLATFORM_EXPORT CanvasNoiseRegion {
 public:
  CanvasNoiseRegion();
  ~CanvasNoiseRegion();

  void Add(const gfx::Rect& rect);
  void Subtract(const gfx::Rect& rect);
  void Clear() { rects_.clear(); }
  bool Intersects(const gfx::Rect& rect) const;
  const std::vector<gfx::Rect>& rects() const { return rects_; }

 private:
  void Compact();

  std::vector<gfx::Rect> rects_;
};

// Returns `image` with the noise applied, or `image` itself when no pixel
// changes.
PLATFORM_EXPORT scoped_refptr<blink::StaticBitmapImage> ApplyCanvasNoise(
    scoped_refptr<blink::StaticBitmapImage> image,
    const CanvasNoiseRegion& region);

// getImageData: `dst` holds the canvas pixels of `dst_rect` read from `image`
// in the ImageData format; rewrites the ones the noise changes.
PLATFORM_EXPORT void ApplyCanvasNoise(blink::StaticBitmapImage& image,
                                      const CanvasNoiseRegion& region,
                                      const gfx::Rect& dst_rect,
                                      const SkPixmap& dst);

}  // namespace nya

#endif  // THIRD_PARTY_BLINK_RENDERER_PLATFORM_NYA_NYA_CANVAS_NOISE_H_
