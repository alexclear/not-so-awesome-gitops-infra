## A small, self-contained SHA-256.
##
## The controller verifies the installed model pack against the digest that
## the role recorded for it. The implementation is the plain FIPS 180-4
## algorithm, so that the verification needs no third-party dependency and
## no external binary on the inference host.

const
  Sha256K: array[64, uint32] = [
    0x428a2f98'u32, 0x71374491'u32, 0xb5c0fbcf'u32, 0xe9b5dba5'u32,
    0x3956c25b'u32, 0x59f111f1'u32, 0x923f82a4'u32, 0xab1c5ed5'u32,
    0xd807aa98'u32, 0x12835b01'u32, 0x243185be'u32, 0x550c7dc3'u32,
    0x72be5d74'u32, 0x80deb1fe'u32, 0x9bdc06a7'u32, 0xc19bf174'u32,
    0xe49b69c1'u32, 0xefbe4786'u32, 0x0fc19dc6'u32, 0x240ca1cc'u32,
    0x2de92c6f'u32, 0x4a7484aa'u32, 0x5cb0a9dc'u32, 0x76f988da'u32,
    0x983e5152'u32, 0xa831c66d'u32, 0xb00327c8'u32, 0xbf597fc7'u32,
    0xc6e00bf3'u32, 0xd5a79147'u32, 0x06ca6351'u32, 0x14292967'u32,
    0x27b70a85'u32, 0x2e1b2138'u32, 0x4d2c6dfc'u32, 0x53380d13'u32,
    0x650a7354'u32, 0x766a0abb'u32, 0x81c2c92e'u32, 0x92722c85'u32,
    0xa2bfe8a1'u32, 0xa81a664b'u32, 0xc24b8b70'u32, 0xc76c51a3'u32,
    0xd192e819'u32, 0xd6990624'u32, 0xf40e3585'u32, 0x106aa070'u32,
    0x19a4c116'u32, 0x1e376c08'u32, 0x2748774c'u32, 0x34b0bcb5'u32,
    0x391c0cb3'u32, 0x4ed8aa4a'u32, 0x5b9cca4f'u32, 0x682e6ff3'u32,
    0x748f82ee'u32, 0x78a5636f'u32, 0x84c87814'u32, 0x8cc70208'u32,
    0x90befffa'u32, 0xa4506ceb'u32, 0xbef9a3f7'u32, 0xc67178f2'u32]

type
  Sha256State = object
    h: array[8, uint32]
    buffer: array[64, byte]
    buffered: int
    length: uint64

proc rotr(value: uint32, bits: int): uint32 =
  (value shr bits) or (value shl (32 - bits))

proc compress(state: var Sha256State, blockBytes: array[64, byte]) =
  var w: array[64, uint32]
  for i in 0 ..< 16:
    w[i] = (uint32(blockBytes[i * 4]) shl 24) or (uint32(blockBytes[i * 4 + 1]) shl 16) or
           (uint32(blockBytes[i * 4 + 2]) shl 8) or uint32(blockBytes[i * 4 + 3])
  for i in 16 ..< 64:
    let s0 = rotr(w[i - 15], 7) xor rotr(w[i - 15], 18) xor (w[i - 15] shr 3)
    let s1 = rotr(w[i - 2], 17) xor rotr(w[i - 2], 19) xor (w[i - 2] shr 10)
    w[i] = w[i - 16] + s0 + w[i - 7] + s1
  var a = state.h[0]
  var b = state.h[1]
  var c = state.h[2]
  var d = state.h[3]
  var e = state.h[4]
  var f = state.h[5]
  var g = state.h[6]
  var h = state.h[7]
  for i in 0 ..< 64:
    let s1 = rotr(e, 6) xor rotr(e, 11) xor rotr(e, 25)
    let ch = (e and f) xor ((not e) and g)
    let temp1 = h + s1 + ch + Sha256K[i] + w[i]
    let s0 = rotr(a, 2) xor rotr(a, 13) xor rotr(a, 22)
    let maj = (a and b) xor (a and c) xor (b and c)
    let temp2 = s0 + maj
    h = g
    g = f
    f = e
    e = d + temp1
    d = c
    c = b
    b = a
    a = temp1 + temp2
  state.h[0] += a
  state.h[1] += b
  state.h[2] += c
  state.h[3] += d
  state.h[4] += e
  state.h[5] += f
  state.h[6] += g
  state.h[7] += h

proc initSha256(): Sha256State =
  result.h = [0x6a09e667'u32, 0xbb67ae85'u32, 0x3c6ef372'u32, 0xa54ff53a'u32,
              0x510e527f'u32, 0x9b05688c'u32, 0x1f83d9ab'u32, 0x5be0cd19'u32]

proc update(state: var Sha256State, data: openArray[byte]) =
  for byte in data:
    state.buffer[state.buffered] = byte
    state.buffered += 1
    if state.buffered == 64:
      compress(state, state.buffer)
      state.length += 512
      state.buffered = 0

proc finishCore(state: var Sha256State): array[8, uint32] =
  ## The padding of the last block, the final compression and the words
  ## of the digest.
  ##
  ## The padding and the final compression are **shared** by the two
  ## encodings: the digest is the digest, and the legacy encoding is an
  ## encoding of it. A legacy encoding that was computed from the state
  ## *before* the final compression was not an encoding of the digest at
  ## all.
  let bitLength = state.length + uint64(state.buffered) * 8
  state.buffer[state.buffered] = 0x80'u8
  state.buffered += 1
  if state.buffered > 56:
    while state.buffered < 64:
      state.buffer[state.buffered] = 0'u8
      state.buffered += 1
    compress(state, state.buffer)
    state.buffered = 0
  while state.buffered < 56:
    state.buffer[state.buffered] = 0'u8
    state.buffered += 1
  for i in 0 ..< 8:
    state.buffer[56 + i] = byte((bitLength shr (56 - i * 8)) and 0xff'u64)
  compress(state, state.buffer)
  state.h

proc finish(state: var Sha256State): string =
  ## The **raw** digest, as 32 bytes in the big-endian order of the
  ## digest.
  let words = finishCore(state)
  var digest = newString(32)
  var index = 0
  for word in words:
    for shift in countdown(24, 0, 8):
      digest[index] = char((word shr shift) and 0xff'u32)
      index += 1
  digest

proc finishLegacy(state: var Sha256State): string =
  ## The digest in the **legacy** encoding.
  ##
  ## The predecessor emitted **eight** bytes for every word of the
  ## digest, and the bytes were the **overlapping** extraction of the
  ## word: the word ``0x7ace8713`` was written as ``07 7a ac ce e8 87
  ## 71 13``. The value was therefore sixty-four bytes long, and it was
  ## not the digest: it was an encoding of the digest.
  ##
  ## The existing records carry it, and it is the only reason it is
  ## computed at all.
  let words = finishCore(state)
  var digest = newStringOfCap(64)
  for word in words:
    for shift in countdown(28, 0, 4):
      digest.add char((word shr shift) and 0xff'u32)
  digest

const
  HexDigits = "0123456789abcdef"

proc toHex(raw: string): string =
  ## The **printable hexadecimal** encoding of a raw digest.
  ##
  ## The predecessor used the raw bytes of the digest as the identity,
  ## and called it hexadecimal: an identity was therefore not printable,
  ## not greppable, and not safely transportable through a journal, a
  ## log line or a command line. The digest is now encoded as
  ## lowercase hexadecimal.
  result = newStringOfCap(raw.len * 2)
  for character in raw:
    let value = int(ord(character))
    result.add HexDigits[(value shr 4) and 0xf]
    result.add HexDigits[value and 0xf]

proc sha256Hex*(data: openArray[byte]): string =
  ## The digest of the data, as **printable lowercase hexadecimal**.
  var state = initSha256()
  state.update(data)
  toHex(state.finish())

proc sha256HexOfText*(text: string): string =
  ## The digest of a **text**, as printable lowercase hexadecimal.
  ##
  ## The digest of a text and the digest of the same text as bytes are
  ## the same digest: the bytes of the text are the bytes of its UTF-8
  ## encoding, and the encoding is the one of the platform.
  var bytes = newSeq[byte](text.len)
  for index, character in text:
    bytes[index] = byte(ord(character))
  sha256Hex(bytes)

proc finishLegacy(state: Sha256State): string =
  ## The digest in the **legacy** encoding: sixty-four bytes, eight per
  ## word, from the most significant byte of the word down.

proc sha256Raw*(data: openArray[byte]): string =
  ## The **legacy** digest of the data: the exact bytes that the
  ## predecessor stored.
  ##
  ## The predecessor emitted **eight** bytes per word, from the most
  ## significant byte of the word down to the least significant one, and
  ## the word was therefore written **twice**: the digest was sixty-four
  ## bytes long, and the last thirty-two of them repeated the first
  ## thirty-two in a different order.
  ##
  ## The value is the one that the **existing** records carry. It is
  ## never written any more: the current identity is the printable
  ## hexadecimal of the digest.
  var state = initSha256()
  state.update(data)
  state.finishLegacy()


proc sha256FileHex*(path: string): string =
  ## The digest of a file, as **printable lowercase hexadecimal**, read
  ## in bounded chunks. An unreadable file is an error and not an empty
  ## digest.
  ##
  ## The predecessor returned the **raw bytes** of the digest and called
  ## them hexadecimal, and the digest of the model pack was therefore
  ## compared with the recorded hexadecimal digest of the pack as binary
  ## against text. The two could never be equal, and the verification of
  ## the pack failed for every pack.
  var handle = open(path, fmRead)
  try:
    var state = initSha256()
    var chunk: array[65536, byte]
    while true:
      let read = handle.readBuffer(addr chunk[0], chunk.len)
      if read <= 0:
        break
      state.update(chunk.toOpenArray(0, read - 1))
    toHex(state.finish())
  finally:
    handle.close()
