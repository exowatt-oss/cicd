import { describe, expect, it } from 'vitest'

import {
  fromHex,
  kvLeaf,
  leafHash,
  mth,
  multiproof,
  toHex,
  verifyLogProof,
  verifyMultiproof,
  type Bytes,
} from './mbsMerkle'

/**
 * Vectors generated with the Build Ledger PoC (rr-attest/ledger/lib/common.py), the reference
 * implementation the MBS server ports: keys/outs = sha256("key<i>") / sha256("out<i>").
 */
const V = {
  "keys": [
    "a819408ce5010ca2e09ef59ac3d89f5ff8595d02b524e61bf8afa894a95d594f",
    "8174099687a26621f4e2cdd7cc03b3dacedb3fb962255b1aafd033cabe831530",
    "b10253764c8b233fb37542e23401c7b450e5a6f9751f3b5a014f6f67e8bc999d",
    "f576104eebeab09651d83acffc77c8b8c6eaa4b767aeab24d7da80f83f51d865",
    "a4b3504c2769fce9547f6dda310dd8b094d630a044d65f5324d4b37310aab714",
    "07e7394e0702340d9fd1d777fbbad2804a5188d1dd07ff580f473bd7645ff205",
    "8dfad052fee5c62957d3ebe1752219a02f45634b2c32a6ac408b26ffcedfb7da",
    "1e3f92d0f678eb83b0bf93855d90699d8ae5dfb4ae023bdf352bd8d93f2060b1",
    "5bda7a9c0fb9e5102411342f9bedf63f37d8835ee6e903e95dd3050fd15af81c",
    "dd9d6e0266d0a3f9adf3748ba973419b373d33434f649276549a1963164e7e49",
    "148bc7fa770e6e057657d90f45b92553689e211e96863a401ec8fb455f3091b1",
    "e964e91cb42e10c4f7e0ecd1a344d4fa24306de8ae45fb20bcd0f482f732cbff",
    "040623b913f92eb696aa476bd8f9bf942fb5e446f3a074a8ef553ae6fd38559c"
  ],
  "outs": [
    "990179ec5064cf7956be1bf2364843b0a58b519e5d88a398f6027970ddeb0eb1",
    "6776128287ef2cb8ead79828e5b76f6eefbd55378c32a6f8a594785c5e0e5997",
    "bb619172719d183053c27a2dedd8eb7f1ca3f3728781137c6cbe8c2825f4fac7",
    "d055b5e2c4225ba0656f331c70a54c4bda4b34e6b838c53b43e3bdba86454760",
    "d8bf048bf51f42327bee60f77c0c14fdc0afd4b6d28ee248959c40deff14e6ec",
    "f76892c4552fb51bd42013c7ad2982256eb08741f97a6df0c3a0cbc0765283df",
    "0ae6cd1cee4270d0740e98dee94d47b64cc3d0f3edc7afe2471940fe638a7995",
    "d1be7467f98aefdd9e91d931b82869c32af139c8e0a753e6611cc0de89d0b5e5",
    "c4da92deeae351a8ef6174445aaff9eac389b6be74519abaaaa66d4d9a1118cc",
    "c02ddef554fec2ee4b2b60992eed2e3933d2c18e2d6ea2348d43653e87698833",
    "821616e0e6a04ad0601d62ec2b1f14753ca39de73497c629712ca4db9ad1c4a5",
    "4e0dab9c6e4a8dfcc829214796238e61581f5ba119bda6adbd6c71177facfd93",
    "405386bf63db4757d1d19873728708a4205898c523db8a9949cea93ce362b898"
  ],
  "kv0": "666820fa791b68edaa35ab7016321c8a0e096a74b4427699148ae1aee99cdc02",
  "leaf0": "37a7f201fddc3a0fe0e67dc7a294a5ec5aaed5b65da5f2236a0a7e3dde100599",
  "roots": {
    "0": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "1": "37a7f201fddc3a0fe0e67dc7a294a5ec5aaed5b65da5f2236a0a7e3dde100599",
    "2": "5066ef4aedd87bbe9b868ca2236512285bb3b690a87d5f30174354f08dc4908b",
    "3": "bef34873dcb481639aa91a81fb1408f54a45bc8094293c073e2de0b924296a61",
    "5": "71983a9f28834732cb95a3580c1ad1ecedd342064b9e4054cc09d8ad91e29ad9",
    "8": "6b70c38f41cfa734adb9eb4e2da6e60380af41428796743a1289c81da79553fc",
    "13": "9de74f454ba44b58ca8d9329750c79cd339a7a10927ebb34ef48360df69fdbb2"
  },
  "wanted": [
    1,
    6,
    7,
    12
  ],
  "proof13": [
    "37a7f201fddc3a0fe0e67dc7a294a5ec5aaed5b65da5f2236a0a7e3dde100599",
    "8d035420097705bd25d39d1767bd0e10f4078e14a578ed4aed94caae3654230e",
    "440b0edf5c8352f87715c9e19c16a33a300f04e8dcef6d4e413fbafae583b0ab",
    "193f0be583ee491fa22f4142f2bc6448a938b14a56fce6ec5cb6ae17ab01b915"
  ],
  "wanted2": [
    0
  ],
  "proof13_0": [
    "f43356a1d4d178869d2b30978d5aa67fa0d39e94378ec6c1692b9949912c021d",
    "8d035420097705bd25d39d1767bd0e10f4078e14a578ed4aed94caae3654230e",
    "a33030b1b114f2dab6b737cabfac909aebd5efd6a95f91755c1d5e2cfb14aabb",
    "2b552c1409a0136ec04a27d23d6f5d0f2a7cf670f1e505c3f77031264500f949"
  ],
  "proof5_4": [
    "4ae4d9f145fc20cb6c16c26f0dbebb068dfb70e283fafee9924ec54744f77a5c"
  ]
}

async function leaves(n: number): Promise<Bytes[]> {
  const out: Bytes[] = []
  for (let i = 0; i < n; i++) out.push(await leafHash(await kvLeaf(V.keys[i], V.outs[i])))
  return out
}

describe('mbsMerkle', () => {
  it('hashes a key/output leaf like the server', async () => {
    expect(await kvLeaf(V.keys[0], V.outs[0])).toBe(V.kv0)
    expect(toHex(await leafHash(V.kv0))).toBe(V.leaf0)
  })

  it('computes RFC 6962 roots for odd and even sizes (and the empty tree)', async () => {
    const all = await leaves(13)
    for (const [n, root] of Object.entries(V.roots)) {
      expect(toHex(await mth(all.slice(0, Number(n)))), `size ${n}`).toBe(root)
    }
  })

  it('builds the same multiproof as the server', async () => {
    const all = await leaves(13)
    expect(await multiproof(all, V.wanted)).toEqual(V.proof13)
    expect(await multiproof(all, [0])).toEqual(V.proof13_0)
    expect(await multiproof(all.slice(0, 5), [4])).toEqual(V.proof5_4)
  })

  it('verifies a valid multiproof and rejects a tampered sibling', async () => {
    const all = await leaves(13)
    const known = new Map(V.wanted.map((i: number) => [i, all[i]] as [number, Bytes]))
    expect(await verifyMultiproof(V.roots['13'], 13, known, V.proof13)).toBe(true)

    const bad = [...V.proof13]
    bad[1] = bad[1].slice(0, -1) + (bad[1].endsWith('0') ? '1' : '0')
    expect(await verifyMultiproof(V.roots['13'], 13, known, bad)).toBe(false)
    // wrong size, short proof, extra proof entry, index out of range
    expect(await verifyMultiproof(V.roots['13'], 14, known, V.proof13)).toBe(false)
    expect(await verifyMultiproof(V.roots['13'], 13, known, V.proof13.slice(1))).toBe(false)
    expect(await verifyMultiproof(V.roots['13'], 13, known, [...V.proof13, V.leaf0])).toBe(false)
    expect(await verifyMultiproof(V.roots['13'], 13, new Map([[13, all[0]]]), V.proof13)).toBe(false)
  })

  it('checks a /log/proof answer end to end', async () => {
    const proof = {
      size: 13,
      root: V.roots['13'],
      indices: V.wanted,
      leaves: V.wanted.map((i: number) => [V.keys[i], V.outs[i]] as [string, string]),
      proof: V.proof13,
    }
    const ok = await verifyLogProof(proof, { size: 13, root: V.roots['13'], keys: [V.keys[1].slice(0, 12)] })
    expect(ok).toMatchObject({ ok: true, count: 4, size: 13 })

    // A forged output for a proven key no longer rebuilds the root.
    const forged = { ...proof, leaves: proof.leaves.map(([k, o], i) => [k, i === 2 ? V.outs[0] : o] as [string, string]) }
    expect((await verifyLogProof(forged)).ok).toBe(false)
    // A root other than the signed tree head is refused before hashing.
    expect(await verifyLogProof(proof, { root: V.roots['8'] })).toMatchObject({ ok: false })
    expect(fromHex('00ff')).toEqual(new Uint8Array([0, 255]))
  })
})
