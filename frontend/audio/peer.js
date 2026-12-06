export function openPeer(api, sid, settings) {
  const peer = new RTCPeerConnection({iceServers: []});
  const channel = peer.createDataChannel("voice", {ordered: true});
  channel.binaryType = "arraybuffer";
  const ready = (async () => {
    await peer.setLocalDescription(await peer.createOffer());
    if (peer.iceGatheringState !== "complete") {
      await new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(Error("ICE gathering timed out.")), 10000);
        peer.onicegatheringstatechange = () => {
          if (peer.iceGatheringState === "complete") {
            clearTimeout(timer);
            resolve();
          }
        };
      });
    }
    const answer = await api("/sessions/" + sid + "/speech/offer", {sdp: peer.localDescription.sdp, ...settings});
    await peer.setRemoteDescription(answer);
  })();
  return {peer, channel, ready};
}
