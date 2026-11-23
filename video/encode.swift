// usage: swift encode.swift <frames dir> <out.mp4> <fps>
import AVFoundation
import AppKit

let a = CommandLine.arguments
guard a.count >= 4, let fps = Int32(a[3]) else { print("usage: encode.swift <frames dir> <out.mp4> <fps>"); exit(2) }
let dir = a[1], outPath = a[2]
let files = (try FileManager.default.contentsOfDirectory(atPath: dir)).filter { $0.hasPrefix("f_") && $0.hasSuffix(".png") }.sorted()
guard !files.isEmpty else { print("no frames"); exit(1) }
let W = 1080, H = 1080
try? FileManager.default.removeItem(atPath: outPath)
try FileManager.default.createDirectory(atPath: (outPath as NSString).deletingLastPathComponent, withIntermediateDirectories: true)
let writer = try AVAssetWriter(outputURL: URL(fileURLWithPath: outPath), fileType: .mp4)
let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
  AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: W, AVVideoHeightKey: H,
  AVVideoCompressionPropertiesKey: [AVVideoAverageBitRateKey: 10_000_000, AVVideoProfileLevelKey: AVVideoProfileLevelH264HighAutoLevel,
                                    AVVideoMaxKeyFrameIntervalKey: 30]])
input.expectsMediaDataInRealTime = false
let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
  kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA, kCVPixelBufferWidthKey as String: W, kCVPixelBufferHeightKey as String: H])
writer.add(input)
guard writer.startWriting() else { print("startWriting failed: \(String(describing: writer.error))"); exit(1) }
writer.startSession(atSourceTime: .zero)

func buffer(_ path: String) -> CVPixelBuffer? {
  guard let img = NSImage(contentsOfFile: path), let cg = img.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return nil }
  var pb: CVPixelBuffer?
  CVPixelBufferCreate(nil, W, H, kCVPixelFormatType_32BGRA, nil, &pb)
  guard let p = pb else { return nil }
  CVPixelBufferLockBaseAddress(p, [])
  let ctx = CGContext(data: CVPixelBufferGetBaseAddress(p), width: W, height: H, bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(p),
                      space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)!
  ctx.draw(cg, in: CGRect(x: 0, y: 0, width: W, height: H))
  CVPixelBufferUnlockBaseAddress(p, [])
  return p
}
for (i, f) in files.enumerated() {
  while !input.isReadyForMoreMediaData { Thread.sleep(forTimeInterval: 0.005) }
  guard let pb = buffer(dir + "/" + f) else { print("cannot read \(f)"); exit(1) }
  if !adaptor.append(pb, withPresentationTime: CMTime(value: Int64(i), timescale: fps)) { print("append failed at \(i): \(String(describing: writer.error))"); exit(1) }
}
input.markAsFinished()
let sem = DispatchSemaphore(value: 0)
writer.finishWriting { sem.signal() }
sem.wait()
if writer.status != .completed { print("failed: \(String(describing: writer.error))"); exit(1) }
let asset = AVURLAsset(url: URL(fileURLWithPath: outPath))
let size = (try? FileManager.default.attributesOfItem(atPath: outPath)[.size] as? Int) ?? 0
print("wrote \(outPath): \(files.count) frames, duration \(CMTimeGetSeconds(asset.duration)) s, \(size) bytes")
