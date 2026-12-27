# This Umbrel's address on the home network, for Local under Scan Network. The app itself
# only sees Docker's network. Nothing is sent: this asks which address a packet would get.
export APP_MINER_AUTOTUNE_HOST_ADDRESS="$(ip -4 route get 192.0.2.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1)"
