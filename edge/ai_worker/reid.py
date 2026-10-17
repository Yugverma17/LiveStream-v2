"""Optional appearance fingerprints (OSNet ReID), used for unique counting and follow re-lock.

If torch/torchreid are missing or the model fails to load, `available` is False and every
caller quietly skips ReID. Detection, tracking and simple counting keep working.

Note: torchreid's pretrained=True loads ImageNet weights, not weights trained for person
re-identification. Swapping in person-ReID weights (e.g. Market-1501) is a planned fix.
"""

import logging

import numpy as np

log = logging.getLogger("reid")

MIN_CROP_PX = 12


class ReID:
    def __init__(self, model_name="osnet_x0_5", device="cuda"):
        self.available = False
        self._model = self._transform = self._torch = None
        try:
            import torch
            import torchreid
            import torchvision.transforms as T
            if device == "cuda" and not torch.cuda.is_available():
                device = "cpu"
            model = torchreid.models.build_model(name=model_name, num_classes=1000, pretrained=True)
            self._model = model.to(device).eval()
            self._transform = T.Compose([
                T.ToPILImage(),
                T.Resize((256, 128)),
                T.ToTensor(),
                T.Normalize(mean=[0.485, 0.456, 0.406], std=[0.229, 0.224, 0.225]),
            ])
            self._torch, self._device = torch, device
            self.available = True
            log.info("OSNet ReID loaded (%s on %s) - appearance features ACTIVE", model_name, device)
        except Exception as e:   # missing package, download failure, GPU error...
            log.warning("ReID unavailable (%s) - unique counts stay 0, follow uses proximity", e)

    def extract(self, crop):
        """Unit-length appearance vector for a BGR crop, or None if unusable."""
        if not self.available or crop is None or crop.shape[0] < MIN_CROP_PX or crop.shape[1] < MIN_CROP_PX:
            return None
        try:
            import cv2
            rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
            tensor = self._transform(rgb).unsqueeze(0).to(self._device)
            with self._torch.no_grad():
                feat = self._model(tensor)
            feat = self._torch.nn.functional.normalize(feat, dim=1)
            return feat.cpu().numpy()[0]
        except Exception as e:
            log.debug("ReID extract failed: %s", e)
            return None

    @staticmethod
    def sim(f1, f2) -> float:
        """Cosine similarity. The norm division matters: the follow signature is an EMA of
        unit vectors, which is no longer unit length."""
        if f1 is None or f2 is None:
            return 0.0
        return float(np.dot(f1, f2) / (np.linalg.norm(f1) * np.linalg.norm(f2) + 1e-8))
