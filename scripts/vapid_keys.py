"""Make askdnd's VAPID key pair for pushes (app/fft/push.py; Roadmap item 49), once. Prints the two Railway variables;
set them with scripts/set-secret.sh (never commit them). A new pair makes every phone's subscription stop working:
each would need turning on again in For you."""

import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def main() -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_numbers().private_value.to_bytes(32, "big")
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    print(f"VAPID_PUBLIC_KEY={b64(public)}")
    print(f"VAPID_PRIVATE_KEY={b64(private)}")


if __name__ == "__main__":
    main()
