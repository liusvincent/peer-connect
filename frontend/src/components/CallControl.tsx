import {
  Mic,
  MicOff,
  Video,
  VideoOff,
  PhoneOff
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
    <div className="flex justify-center gap-7">
      <button 
        type="button" 
        onClick={onCamera}
        disabled={cameraDisabled}
        className={`grid h-11 w-11 place-content-center rounded-full transition ${
            cameraEnabled
              ? "bg-zinc-700 text-gray-200"
              : "bg-red-300 text-gray"
          } disabled:opacity-50`}
      >
        {cameraEnabled ? <Video /> : <VideoOff />}
      </button>

      <button 
        type="button" 
        onClick={onMic}
        disabled={micDisabled}
        className={`grid h-11 w-11 place-content-center rounded-full transition ${
          micEnabled
            ? "bg-zinc-700 text-gray-200"
            : "bg-red-300 text-gray"
        } disabled:opacity-50`}
      >
        {micEnabled ? <Mic /> : <MicOff />}
      </button>

      <button 
        type="button" 
        onClick={onEnd}
        disabled={endDisabled}
        className="grid h-11 w-11 place-content-center rounded-full transition bg-red-600 disabled:opacity-50"
      >
        <PhoneOff />
      </button>
    </div>
  );
}
