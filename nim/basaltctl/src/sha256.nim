## A small, self-contained SHA-256.
##
## The controller verifies the installed model pack against the digest that
## the role recorded for it. The implementation is the plain FIPS 180-4
## algorithm, so that the verification needs no third-party dependency and
## no external binary on the inference host.

import std/[os, strutils]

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

proc finish(state: var Sha256State): string =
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
  var digest = newStringOfCap(64)
  for word in state.h:
    for shift in countdown(28, 0, 4):
      digest.add char((word shr shift) and 0xff'u32)
  digest

proc sha256Hex*(data: openArray[byte]): string =
  var state = initSha256()
  state.update(data)
  state.finish().toLowerAscii

proc sha256FileHex*(path: string): string =
  ## The digest of a file, read in bounded chunks. An unreadable file is
  ## an error and not an empty digest.
  var handle = open(path, fmRead)
  try:
    var state = initSha256()
    var chunk: array[65536, byte]
    while true:
      let read = handle.readBuffer(addr chunk[0], chunk.len)
      if read <= 0:
        break
      state.update(chunk.toOpenArray(0, read - 1))
    state.finish().toLowerAscii
  finally:
    handle.close()
