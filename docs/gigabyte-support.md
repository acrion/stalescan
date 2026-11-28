# Correspondence with GIGABYTE's support

My trio of messages, transmitted via GIGABYTE’s support portal, alongside GIGABYTE’s three responses, unaltered. The invoice I included with the second message is not reproduced here.

## 20 November 2026: my question

> Subject: AORUS Gen4 7000s SSD 2TB (GP-AG70S2TB) with firmware EIFM31.3: is there a newer firmware?
>
> Hello,
>
> I possess two AORUS Gen4 7000s SSD 2TB (GP-AG70S2TB), each equipped with firmware EIFM31.3, bought in September 2022 as part of a complete PC.
>
> On both drives, data that has not been rewritten for some months is retrieved at a notably slow pace. A single 128 KiB read requires 10 to 30 ms for such data, in contrast to 0.3 to 0.7 ms for data written within the past few weeks. Read sequentially, an older file delivers 8 to 28 MiB/s, whereas a newer one achieves over 1200 MiB/s. SMART reports no anomalies: no media errors, 100 % available spare, 20 % used. As soon as the data is written again, it becomes fast once more.
>
> Other manufacturers employing the same controller have published a firmware version from the same line that addresses exactly this. An example is EIFM31.7, whose release note says "Improved performance for handling of aged data blocks".
>
> The SSD Toolbox B26.0305.1, as far as I can determine, includes solely the update from EIFM21.1 to EIFM21.2 for this controller and contains no updates for drives with EIFM31.x.
>
> My inquiries:
>
> 1. Is there a firmware update available for the GP-AG70S2TB that is newer than EIFM31.3, or is such an update planned?
> 2. If such a firmware exists, how can I get it? My system operates on Linux, so a firmware file compatible with nvme-cli would be ideal for installation. If that is not possible, I can alternatively boot into Windows to perform the update.
>
> Thank you and kind regards

## By 23 November 2026: GIGABYTE's answer

> Dear acrion,
>
> Kindly click [here](https://www.gigabyte.com/SSD/AORUS-Gen4-7000s-SSD-2TB/support) to download and install the latest version of SSD Toolbox. Then, check whether any firmware updates are available for your SSD.
>
> If no firmware update is detected, it means that no newer firmware is currently available for this model.
>
> Please note that SSD firmware updates are supported only on the Windows platform.
>
> If there is anything we can assist you further with the issue or any feedback, feel free to contact us again along with the invoice to verify channel information as different term may apply. After we will try our best to assist. Cases without updates in 7 days will be closed until further information is received.

## 24 November 2026: my reply

> Hello,
>
> Thank you for your reply.
>
> The SSD Toolbox you provided corresponds to the version I mentioned in my inquiry: B26.0305.1 from 18 March 2026, which remains the most recent release on the support page. I have examined it. As far as I can see, the Toolbox does not look up available firmware online; instead, it evaluates the drive’s firmware against a list included with the software (FirmwareModules.xml). Regarding the Phison E18 controller used in the GP-AG70S2TB, this list includes only one entry: the update from EIFM21.1 to EIFM21.2. Given that my drives operate on EIFM31.3, the Toolbox will report that no update is available, regardless of whether GIGABYTE has a more recent firmware for them. Its result therefore cannot answer my query, which is why I am reaching out to you directly.
>
> Thus, my inquiries remain unresolved:
>
> 1. Does GIGABYTE have a firmware update for the GP-AG70S2TB that is newer than EIFM31.3, such as a version built upon EIFM31.7, even if it is not delivered via the SSD Toolbox?
> 2. If not, is the release of such an update planned?
>
> If you are unable to answer this query independently, I would appreciate it if you could pass it along to the SSD product team. The effect is considerable: on both drives, data that has not been rewritten for several months is read at speeds ranging from 8 to 28 MiB/s rather than over 1200 MiB/s, and the newer firmware from the same Phison product line addresses exactly this issue.
>
> I have attached the invoice for the PC that the two drives were included with.
>
> Thank you and kind regards

## 26 November 2026: GIGABYTE's answer

> Dear acrion,
>
> Please note that if no firmware update is detected through the latest version of SSD Toolbox, it means that no newer firmware update is currently available for your SSD model.
>
> Should a newer firmware version become available in the future, it will be released through SSD Toolbox.
>
> Thank you for your understanding.
>
> Feel free to contact us again anytime if you have any feedback or need any support from us. Cases without updates in 7 days will be closed until further information is received.
>
> Regards,
> GIGABYTE

## 26 November 2026: my third message

> Hello,
>
> please escalate this case to your SSD product team. Your last two replies do not answer my question, and the SSD Toolbox cannot answer it. In plain words:
>
> 1. The controller chip of this SSD and its firmware come from the supplier Phison (controller PS5018-E18), not from GIGABYTE. Phison delivers the same chip and the same firmware to other SSD brands, Corsair among them.
>
> 2. This firmware has a fault. Files that have been on the drive for a few months are read at least 40 times slower than new ones: at 8 to 28 MiB/s instead of more than 1200 MiB/s, on a drive that is advertised with up to 7000 MB/s. Both of my drives show it. One of them also stopped responding for more than 30 seconds, several times, and that damaged a virtual machine stored on it.
>
> 3. The corrected firmware exists. Corsair released it to its customers on 24 July 2025 as version EIFM31.7, with the note "Improved performance for handling of aged data blocks". GIGABYTE has not released it: my drives still run version EIFM31.3, and that is the only reason why your SSD Toolbox finds no update.
>
> My two questions:
>
> A. Will GIGABYTE release EIFM31.7 or a newer version for the AORUS Gen4 7000s SSD 2TB (GP-AG70S2TB), and when?
>
> B. If not: will GIGABYTE replace both drives under its five-year warranty with drives that do not have this fault? They were bought in September 2022, and the invoice is attached to my previous message.
>
> Please do not refer me to the SSD Toolbox again. If you cannot answer A and B yourself, pass the case on to someone who can, and tell me that you have done so. Without an answer to both questions within 14 days, I will publish my measurements together with this correspondence.
>
> Kind regards

## 27 November 2026: GIGABYTE's answer

> Dear acrion,
>
> Regarding your inquiries:
>
> If a newer firmware version becomes available for the AORUS Gen4 7000s SSD2TB, it will be made available through the SSD Toolbox or published directly on the official website under the product's support page here.
>
> Regarding warranty coverage and potential replacement of your SSDs, warranty and RMA arrangements are generally handled through the original supplier or retailer. The applicable warranty terms are subject to your purchase agreement. Therefore, we kindly recommend contacting your original supplier with the purchase invoice and explaining the reported issues so they can assist you with the standard RMA procedure and determine the available service options.
>
> Feel free to contact us again anytime if you have any feedback or need any support from us. Cases without updates in 7 days will be closed until further information is received.
>
> Regards,
> GIGABYTE
