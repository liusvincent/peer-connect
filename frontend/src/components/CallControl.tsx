import {
  Mic,
  MicOff,
  Video,
  VideoOff,
  PhoneOff,
} from "lucide-react";

type CallControlProps = {
  cameraEnabled: boolean;
  micEnabled: boolean;
  onCamera: () => void;
  onMic: () => void;
  onEnd: () => void;
  cameraDisabled?: boolean;
  micDisabled?: boolean;
  endDisabled?: boolean;
};

export default function CallControl({
  cameraEnabled,
  micEnabled,
  onCamera,
  onMic,
  onEnd,
  cameraDisabled = false,
  micDisabled = false,
  endDisabled = false,
}: CallControlProps) {
  return (
    <div className="flex justify-center">
      <div className="flex items-center gap-2 rounded-full bg-[#202124] p-2">
        <button
          type="button"
          onClick={onCamera}
          disabled={cameraDisabled}
          aria-label={cameraEnabled ? "Turn camera off" : "Turn camera on"}
          aria-pressed={cameraEnabled}
          className={`grid h-12 w-12 place-content-center rounded-full transition-colors hover:brightness-100 ${
            cameraEnabled
              ? "bg-[#3c4043] text-white hover:bg-[#4a4d51]"
              : "bg-[#f9dedc] text-[#8c1d18] hover:bg-[#f2c8c5]"
          } disabled:opacity-50`}
        >
          {cameraEnabled ? <Video size={20} /> : <VideoOff size={20} />}
        </button>

        <button
          type="button"
          onClick={onMic}
          disabled={micDisabled}
          aria-label={micEnabled ? "Mute microphone" : "Unmute microphone"}
          aria-pressed={micEnabled}
          className={`grid h-12 w-12 place-content-center rounded-full transition-colors hover:brightness-100 ${
            micEnabled
              ? "bg-[#3c4043] text-white hover:bg-[#4a4d51]"
              : "bg-[#f9dedc] text-[#8c1d18] hover:bg-[#f2c8c5]"
          } disabled:opacity-50`}
        >
          {micEnabled ? <Mic size={20} /> : <MicOff size={20} />}
        </button>

        <button
          type="button"
          onClick={onEnd}
          disabled={endDisabled}
          aria-label="Leave room"
          className="grid h-12 w-16 place-content-center rounded-full bg-[#d93025] text-white transition-colors hover:bg-[#b3261e] hover:brightness-100 disabled:opacity-50"
        >
          <PhoneOff size={20} />
        </button>
      </div>
    </div>
  );
}
