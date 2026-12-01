// Copyright 2026 Nya Browser
// Use of this source code is governed by a BSD-style license.

#ifndef THIRD_PARTY_BLINK_RENDERER_MODULES_ENCRYPTEDMEDIA_NYA_WIDEVINE_PRIVACY_H_
#define THIRD_PARTY_BLINK_RENDERER_MODULES_ENCRYPTEDMEDIA_NYA_WIDEVINE_PRIVACY_H_

#include <cstdint>
#include <optional>
#include <vector>

#include "base/containers/span.h"

namespace nya {

// The SignedDrmCertificate a license server answers a service certificate
// request with (a SignedMessage of type SERVICE_CERTIFICATE), or an empty span.
base::span<const uint8_t> WidevineServiceCertificate(
    base::span<const uint8_t> message);

// Chrome on Windows sends its Widevine client identification encrypted for the
// service certificate; the Linux CDM sends it in the clear, platform name and
// device certificate included. Rewrites a license request into the shape the
// Windows CDM sends: the client identification, padded to the size of one that
// carries Verified Media Path data, is encrypted for |service_certificate|, and
// the signature becomes random bytes the size of an RSA-2048 signature. License
// servers reject the result. Returns nullopt when |message| carries no clear
// client identification or |service_certificate| is unusable.
std::optional<std::vector<uint8_t>> EncryptWidevineClientId(
    base::span<const uint8_t> message,
    base::span<const uint8_t> service_certificate);

}  // namespace nya

#endif  // THIRD_PARTY_BLINK_RENDERER_MODULES_ENCRYPTEDMEDIA_NYA_WIDEVINE_PRIVACY_H_
