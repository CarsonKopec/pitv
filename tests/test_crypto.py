"""The cryptography on its own, without any networking: the group behind the link code (SPAKE2),
the code exchange itself, the session keys, and the message channel."""
import os, random, sys
from decimal import Decimal, getcontext

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lobbytest import workdir

workdir("crypto")
import tvctl
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

fails = []
def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{extra}]" if extra and not cond else ""))
    if not cond: fails.append(label)

def raises(fn, *exc):
    try:
        fn()
    except exc or Exception:
        return True
    return False

# ---------------------------------------------------------------- the group
# RFC 3526 builds its 3072-bit prime from pi: 2^3072 - 2^3008 - 1 + 2^64 * (floor(2^2942 * pi) + 1690314).
# Rebuild it from that formula instead of trusting the hex digits copied into tvctl.py.
getcontext().prec = 1100  # 2^2942 is about 10^886

def arctan_inv(x):
    x = Decimal(x)
    total, term, n, sign, x2 = Decimal(0), 1 / x, 1, 1, x * x
    while True:
        t = term / n
        if t == 0 or abs(t) < Decimal(10) ** -1090:
            return total
        total += sign * t
        term /= x2
        n += 2
        sign = -sign

pi = 16 * arctan_inv(5) - 4 * arctan_inv(239)  # Machin's formula
rfc = 2**3072 - 2**3008 - 1 + 2**64 * (int(Decimal(2) ** 2942 * pi) + 1690314)
P, Q = tvctl._P, tvctl._Q

def probably_prime(n, rounds=24):
    d, r = n - 1, 0
    while d % 2 == 0:
        d //= 2; r += 1
    rng = random.Random(1)
    for _ in range(rounds):
        x = pow(rng.randrange(2, n - 2), d, n)
        if x in (1, n - 1):
            continue
        for _ in range(r - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True

check("the prime is RFC 3526's 3072-bit prime, rebuilt from its formula", P == rfc and P.bit_length() == 3072)
check("it's a safe prime: P and (P-1)/2 are both prime", probably_prime(P) and probably_prime(Q))
check("the generator and both masks are in the prime-order subgroup",
      all(pow(v, Q, P) == 1 and v not in (1, P - 1) for v in (tvctl._G, tvctl._M, tvctl._N)))
check("the two masks differ", tvctl._M != tvctl._N)

# ---------------------------------------------------------------- the code exchange
pi_side = tvctl.LinkCode("123456")
Y, hub_keys = tvctl.link_as_hub("123456", "abcdef0123456789", tvctl._pad(pi_side.X))
pi_keys = pi_side.keys("abcdef0123456789", Y)
check("same code on both sides: the same keys", pi_keys == hub_keys)
check("...and all of them are different from each other", len({v for v in pi_keys.values()}) == len(pi_keys))

pi_side = tvctl.LinkCode("123456")
Y, hub_keys = tvctl.link_as_hub("123457", "abcdef0123456789", tvctl._pad(pi_side.X))
pi_keys = pi_side.keys("abcdef0123456789", Y)
check("a code one digit off: no key in common", not any(pi_keys[k] == hub_keys[k] for k in pi_keys))

pi_side = tvctl.LinkCode("123456")
Y, hub_keys = tvctl.link_as_hub("123456", "abcdef0123456789", tvctl._pad(pi_side.X))
check("the keys are bound to the Pi's id", pi_side.keys("0000000000000000", Y) != hub_keys)
check("a new exchange with the same code gives new keys",
      tvctl.link_as_hub("123456", "abcdef0123456789", tvctl._pad(pi_side.X))[1]["encrypt"] != hub_keys["encrypt"])
check("the code is not readable from what's sent", b"123456" not in tvctl._pad(pi_side.X) + Y)

bad = {"zero": tvctl._pad(0), "one": tvctl._pad(1), "P-1": tvctl._pad(P - 1), "P": tvctl._pad(P),
       "short": tvctl._pad(5)[1:], "long": b"\x00" + tvctl._pad(5)}
check("malformed exchange messages are refused (0, 1, P-1, P, wrong length)",
      all(raises(lambda v=v: tvctl.link_as_hub("123456", "abcdef0123456789", v), ValueError) for v in bad.values()))
check("...on the Pi's side too",
      all(raises(lambda v=v: tvctl.LinkCode("123456").keys("abcdef0123456789", v), ValueError) for v in bad.values()))

# ---------------------------------------------------------------- sessions and messages
def session():
    pi_e, hub_e = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    pe, he = tvctl._raw(pi_e.public_key()), tvctl._raw(hub_e.public_key())
    return (tvctl._session_keys(pi_e.exchange(hub_e.public_key()), pe, he),
            tvctl._session_keys(hub_e.exchange(pi_e.public_key()), pe, he))

pi_keys, hub_keys = session()
check("both ends derive the same three session keys", pi_keys == hub_keys and len(set(pi_keys)) == 3)
check("every session has new keys", session()[0][1] != pi_keys[1])

pi_ch, hub_ch = tvctl.Channel(pi_keys, "s1", pi_side=True), tvctl.Channel(hub_keys, "s1", pi_side=False)
sealed = pi_ch.seal(7, b'{"op": "sync"}')
check("Pi -> hub message opens at the hub", hub_ch.open(7, sealed) == b'{"op": "sync"}')
check("hub -> Pi message opens at the Pi", pi_ch.open(8, hub_ch.seal(8, b"ok")) == b"ok")
check("a message can't be sent back to its sender", raises(lambda: pi_ch.open(7, sealed), InvalidTag))
check("a message only opens with its own number", raises(lambda: hub_ch.open(8, sealed), InvalidTag))
flipped = bytearray(sealed); flipped[3] ^= 1
check("a changed message is refused", raises(lambda: hub_ch.open(7, bytes(flipped)), InvalidTag))
other = tvctl.Channel(hub_keys, "s2", pi_side=False)
check("a message only opens in its own session", raises(lambda: other.open(7, sealed), InvalidTag))

print("\nALL PASSED" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
