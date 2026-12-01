// Copyright 2026 Nya Browser
// Use of this source code is governed by a BSD-style license.

#include "third_party/blink/renderer/modules/encryptedmedia/nya_widevine_privacy.h"

#include <array>

#include "crypto/aes_cbc.h"
#include "crypto/random.h"
#include "third_party/boringssl/src/include/openssl/rsa.h"

namespace nya {

namespace {

// SignedMessage.type values.
constexpr uint64_t kLicenseRequest = 1;
constexpr uint64_t kServiceCertificate = 5;

// LicenseRequest.encrypted_client_id.
constexpr uint32_t kEncryptedClientId = 8;
// ClientIdentification.vmp_data.
constexpr uint32_t kVmpData = 7;

// The Windows CDM signs with an RSA-2048 device key.
constexpr size_t kWindowsSignatureSize = 256;
// The client identification of the Windows CDM carries Verified Media Path
// data, the same for every install of a Chrome version: encrypted_client_id
// is 3632 bytes in a widevinecdm.dll 4.10 license request.
constexpr size_t kWindowsClientIdSize = 3620;

struct Field {
  uint32_t number = 0;
  uint8_t wire_type = 0;
  uint64_t varint = 0;
  // Payload of a length-delimited field.
  base::span<const uint8_t> bytes;
  // The whole field, tag included.
  base::span<const uint8_t> raw;
};

std::optional<uint64_t> ReadVarint(base::span<const uint8_t> in, size_t& pos) {
  uint64_t value = 0;
  for (int shift = 0; shift < 64 && pos < in.size(); shift += 7) {
    const uint8_t byte = in[pos++];
    value |= static_cast<uint64_t>(byte & 0x7f) << shift;
    if (!(byte & 0x80)) {
      return value;
    }
  }
  return std::nullopt;
}

std::optional<std::vector<Field>> Parse(base::span<const uint8_t> in) {
  std::vector<Field> fields;
  size_t pos = 0;
  while (pos < in.size()) {
    const size_t start = pos;
    const std::optional<uint64_t> tag = ReadVarint(in, pos);
    if (!tag || (*tag >> 3) == 0 || (*tag >> 3) > UINT32_MAX) {
      return std::nullopt;
    }
    Field field;
    field.number = static_cast<uint32_t>(*tag >> 3);
    field.wire_type = static_cast<uint8_t>(*tag & 7);
    switch (field.wire_type) {
      case 0: {
        const std::optional<uint64_t> value = ReadVarint(in, pos);
        if (!value) {
          return std::nullopt;
        }
        field.varint = *value;
        break;
      }
      case 1:
      case 5: {
        const size_t size = field.wire_type == 1 ? 8 : 4;
        if (in.size() - pos < size) {
          return std::nullopt;
        }
        pos += size;
        break;
      }
      case 2: {
        const std::optional<uint64_t> size = ReadVarint(in, pos);
        if (!size || *size > in.size() - pos) {
          return std::nullopt;
        }
        field.bytes = in.subspan(pos, static_cast<size_t>(*size));
        pos += static_cast<size_t>(*size);
        break;
      }
      default:
        return std::nullopt;
    }
    field.raw = in.subspan(start, pos - start);
    fields.push_back(field);
  }
  return fields;
}

const Field* Find(const std::vector<Field>& fields,
                  uint32_t number,
                  uint8_t wire_type) {
  for (const Field& field : fields) {
    if (field.number == number && field.wire_type == wire_type) {
      return &field;
    }
  }
  return nullptr;
}

size_t VarintSize(uint64_t value) {
  size_t size = 1;
  while (value >= 0x80) {
    value >>= 7;
    ++size;
  }
  return size;
}

void AppendVarint(std::vector<uint8_t>& out, uint64_t value) {
  while (value >= 0x80) {
    out.push_back(static_cast<uint8_t>(value | 0x80));
    value >>= 7;
  }
  out.push_back(static_cast<uint8_t>(value));
}

void AppendRaw(std::vector<uint8_t>& out, base::span<const uint8_t> bytes) {
  out.insert(out.end(), bytes.begin(), bytes.end());
}

void AppendBytes(std::vector<uint8_t>& out,
                 uint32_t number,
                 base::span<const uint8_t> bytes) {
  AppendVarint(out, (uint64_t{number} << 3) | 2);
  AppendVarint(out, bytes.size());
  AppendRaw(out, bytes);
}

// Appends random vmp_data so that |client_id| grows to |target| bytes.
void PadClientId(std::vector<uint8_t>& client_id, size_t target) {
  if (target <= client_id.size() + 2) {
    return;
  }
  const size_t room = target - client_id.size() - 1;
  size_t size = room - VarintSize(room);
  while (VarintSize(size) + size > room) {
    --size;
  }
  AppendBytes(client_id, kVmpData, crypto::RandBytesAsVector(size));
}

}  // namespace

base::span<const uint8_t> WidevineServiceCertificate(
    base::span<const uint8_t> message) {
  const std::optional<std::vector<Field>> fields = Parse(message);
  if (!fields) {
    return {};
  }
  const Field* type = Find(*fields, 1, 0);
  const Field* certificate = Find(*fields, 2, 2);
  if (!type || type->varint != kServiceCertificate || !certificate) {
    return {};
  }
  return certificate->bytes;
}

std::optional<std::vector<uint8_t>> EncryptWidevineClientId(
    base::span<const uint8_t> message,
    base::span<const uint8_t> service_certificate) {
  const std::optional<std::vector<Field>> signed_message = Parse(message);
  if (!signed_message) {
    return std::nullopt;
  }
  const Field* type = Find(*signed_message, 1, 0);
  const Field* msg = Find(*signed_message, 2, 2);
  if (!type || type->varint != kLicenseRequest || !msg) {
    return std::nullopt;
  }
  const std::optional<std::vector<Field>> request = Parse(msg->bytes);
  const Field* client_id = request ? Find(*request, 1, 2) : nullptr;
  if (!client_id) {
    return std::nullopt;
  }

  // SignedDrmCertificate.drm_certificate: serial_number (2), public_key (4,
  // PKCS#1 RSAPublicKey) and provider_id (7).
  const std::optional<std::vector<Field>> signed_certificate =
      Parse(service_certificate);
  const Field* certificate_bytes =
      signed_certificate ? Find(*signed_certificate, 1, 2) : nullptr;
  if (!certificate_bytes) {
    return std::nullopt;
  }
  const std::optional<std::vector<Field>> certificate =
      Parse(certificate_bytes->bytes);
  const Field* public_key = certificate ? Find(*certificate, 4, 2) : nullptr;
  if (!public_key) {
    return std::nullopt;
  }
  const Field* serial = Find(*certificate, 2, 2);
  const Field* provider_id = Find(*certificate, 7, 2);
  bssl::UniquePtr<RSA> rsa(RSA_public_key_from_bytes(public_key->bytes.data(),
                                                     public_key->bytes.size()));
  if (!rsa) {
    return std::nullopt;
  }

  std::vector<uint8_t> client(client_id->bytes.begin(), client_id->bytes.end());
  const std::optional<std::vector<Field>> client_fields = Parse(client);
  if (client_fields && !Find(*client_fields, kVmpData, 2)) {
    PadClientId(client, kWindowsClientIdSize);
  }

  // EncryptedClientIdentification: AES-128-CBC under a privacy key that is
  // wrapped with RSA-OAEP (SHA-1) for the service.
  const auto privacy_key = crypto::RandBytesAsArray<16>();
  const auto iv = crypto::RandBytesAsArray<crypto::aes_cbc::kBlockSize>();
  const std::vector<uint8_t> encrypted_client =
      crypto::aes_cbc::Encrypt(privacy_key, iv, client);
  std::vector<uint8_t> encrypted_key(RSA_size(rsa.get()));
  size_t encrypted_key_size = 0;
  if (!RSA_encrypt(rsa.get(), &encrypted_key_size, encrypted_key.data(),
                   encrypted_key.size(), privacy_key.data(), privacy_key.size(),
                   RSA_PKCS1_OAEP_PADDING)) {
    return std::nullopt;
  }
  encrypted_key.resize(encrypted_key_size);

  std::vector<uint8_t> encrypted_client_id;
  if (provider_id) {
    AppendBytes(encrypted_client_id, 1, provider_id->bytes);
  }
  if (serial) {
    AppendBytes(encrypted_client_id, 2, serial->bytes);
  }
  AppendBytes(encrypted_client_id, 3, encrypted_client);
  AppendBytes(encrypted_client_id, 4, iv);
  AppendBytes(encrypted_client_id, 5, encrypted_key);

  // Fields stay in field-number order, as a protobuf serializer writes them.
  std::vector<uint8_t> new_request;
  bool inserted = false;
  for (const Field& field : *request) {
    if (field.number == 1) {
      continue;
    }
    if (!inserted && field.number > kEncryptedClientId) {
      AppendBytes(new_request, kEncryptedClientId, encrypted_client_id);
      inserted = true;
    }
    AppendRaw(new_request, field.raw);
  }
  if (!inserted) {
    AppendBytes(new_request, kEncryptedClientId, encrypted_client_id);
  }

  // The CDM's signature covers the original request; checked against the
  // public Linux device key it would give that request away.
  std::vector<uint8_t> out;
  for (const Field& field : *signed_message) {
    if (field.number == 2 && field.wire_type == 2) {
      AppendBytes(out, 2, new_request);
    } else if (field.number == 3 && field.wire_type == 2) {
      AppendBytes(out, 3, crypto::RandBytesAsVector(kWindowsSignatureSize));
    } else {
      AppendRaw(out, field.raw);
    }
  }
  return out;
}

}  // namespace nya
