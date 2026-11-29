# Training kit: five candidates, one epoch first

All five models train with the same config (`configs/repair_qlora.json`: max_len 3072, LoRA r=16, 8,000
training examples, cosine schedule over 2 epochs) on the frozen gold data. Each one pauses after epoch 1 with
a full checkpoint, so epoch 2 can be decided from the measured time and continues exactly where it stopped.

1. Free the GPU (no Ollama model loaded, no SVAGA batch running) and check the machine:
   `python ml\training\preflight.py --gold data\swe_smith_gold`
2. Epoch 1 for all five, one after another (about 5 to 7 hours each on the RTX 5080 Laptop, estimated):
   `.\ml\training\kit\train_epoch1_all.ps1`
3. See where things stand at any time:
   `python ml\training\kit\status.py --out adapters`
4. If there is time, epoch 2 for all (or some) models:
   `.\ml\training\kit\continue_epoch2.ps1`

Interrupted (sleep, crash, restart)? Run the same script again: each model continues from its newest
checkpoint (saved every 200 steps), and finished or paused models are not retrained.

Per model, `adapters\<model>\` holds `adapter-epoch1\` (and `adapter-epoch2\`), `adapter\` (latest completed
epoch), `progress.json` (epoch times, pinned base revision, MLflow run id), `run.json` and `train.log`.

Fairness: every model gets the same epochs. If only some models get epoch 2, compare them at epoch 1
(adapter-epoch1) as well, or the comparison favours the ones trained longer.
