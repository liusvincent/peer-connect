import { useLocalMedia } from "../hooks/useLocalMedia";
import VideoPlayer from "./VideoPlayer";

import {
  Mic,
  MicOff,
  Video,
  VideoOff,
} from "lucide-react";

export default function VideoPreview() {
  const { stream, cameraEnabled, micEnabled, setCameraEnabled, setMicEnabled } =
    useLocalMedia();

  return (
    <div className="relative aspect-video w-full overflow-hidden rounded-xl bg-[#303134]">
      {stream && (
        <VideoPlayer
          stream={stream}
          muted
          className={cameraEnabled ? "" : "invisible"}
        />
      )}

      {!stream && (
        <div className="absolute inset-0 grid place-content-center text-white">
          <p className="text-md text-zinc-300">
            Camera unavailable
          </p>
        </div>
      )}

      {stream && !cameraEnabled && (
       <div className="absolute inset-0 grid place-content-center text-white">
          <p className="mt-3 text-md text-zinc-300">
            Camera is off
          </p>
        </div>
      )}

      <div className="absolute bottom-3 left-1/2 flex -translate-x-1/2 items-center gap-2 rounded-full bg-[#202124] p-2">
        <button
          type="button"
          onClick={() => setMicEnabled(!micEnabled)}
          aria-label={micEnabled ? "Mute microphone" : "Unmute microphone"}
          aria-pressed={micEnabled}
          className={`grid h-12 w-12 place-content-center rounded-full transition-colors hover:brightness-100 ${
            micEnabled
              ? "bg-[#3c4043] text-white hover:bg-[#4a4d51]"
              : "bg-[#f9dedc] text-[#8c1d18] hover:bg-[#f2c8c5]"
          }`}
        >
          {micEnabled ? <Mic size={20} /> : <MicOff size={20} />}
        </button>

        <button
          type="button"
          onClick={() => setCameraEnabled(!cameraEnabled)}
          aria-label={cameraEnabled ? "Turn camera off" : "Turn camera on"}
          aria-pressed={cameraEnabled}
          className={`grid h-12 w-12 place-content-center rounded-full transition-colors hover:brightness-100 ${
            cameraEnabled
              ? "bg-[#3c4043] text-white hover:bg-[#4a4d51]"
              : "bg-[#f9dedc] text-[#8c1d18] hover:bg-[#f2c8c5]"
          }`}
        >
          {cameraEnabled ? <Video size={20} /> : <VideoOff size={20} />}
        </button>
      </div>
    </div>
  );
}
