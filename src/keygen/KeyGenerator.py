import math
import os
import random
from collections import Counter
from simulator.GlobalConfig import GlobalConfig
from utils.utils import write_output
from utils.Logging import initialize_logging, log_key_statistics
from utils.ConfigValidator import validate_keygen_config
from .distributions.normal import NormalDistribution
from .distributions.uniform import UniformDistribution
from .distributions.poisson import PoissonDistribution
from .distributions.zipf import ZipfDistribution


class KeyGenerator:
    def __init__(self, config):
        """
        Initialize the KeyGenerator from the supplied configuration.

        Args:
            config (dict): Simulation and key-generation configuration. Expected
                fields include:
                - streams (int): Number of independent streams to generate.
                - steps (int): Number of steps in each stream.
                - number_of_keys (int): Number of distinct keys available.
                - arrival_rate (int): Requested number of records generated per step.
                - arrival_rate_ot (number, optional): Percentage change applied to
                  the arrival rate after each step. If omitted or false, no trend
                  adjustment is applied.
                - spike_probability (number): Probability, expressed as a percentage,
                  of applying an arrival-rate spike at a step.
                - spike_magnitude (number): Maximum absolute percentage change for
                  a spike; the actual change is sampled uniformly from the
                  negative to positive magnitude.
                - distribution (dict): Distribution settings:
                    - type (str): One of "normal", "uniform", "poisson", or "zipf".
                    - mean (number): Mean parameter for the normal distribution.
                    - stddev (number): Standard deviation for the normal distribution.
                    - lambda (number): Rate parameter for the Poisson distribution.
                    - alpha (number): Exponent parameter for the Zipf distribution.

        Attributes:
            config (dict): The original configuration.
            streams (int): Number of independent streams.
            steps (int): Number of steps per stream.
            num_keys (int): Number of distinct keys.
            arrival_rate (int): Current number of records requested per step.
            initial_arrival_rate (int): Initial arrival rate, used as a lower bound
                when a spike is applied.
            arrival_rate_ot (number or None): Optional arrival-rate trend setting.
            spike_probability (number): Probability of applying a spike, in percent.
            spike_magnitude (number): Maximum absolute spike size, in percent.
            dist_type (str): Name of the configured distribution.
            distribution: Distribution object used to generate records.
            extra_dir (str): Directory used for additional logs.
            key_logger: Logger used to record per-step key statistics.
        """

        # Validate the keygen configuration before proceeding
        validate_keygen_config(config)

        self.config = config
        self.streams = config["streams"]
        self.steps = config["steps"]
        self.num_keys = config["number_of_keys"]
        self.arrival_rate = config["arrival_rate"]
        self.initial_arrival_rate = self.arrival_rate
        self.arrival_rate_ot = config.get("arrival_rate_ot", None)
        self.spike_probability = config["spike_probability"]
        self.spike_magnitude = config["spike_magnitude"]
        self.dist_type = config["distribution"]["type"]

        # Initialize the key distribution
        self.distribution = self._init_distribution()

        self.extra_dir = GlobalConfig.extra_dir

        # Initialize logging
        _, _, self.key_logger = initialize_logging(-1, self.extra_dir)

    def _init_distribution(self):
        """
        Create the configured distribution object.

        Each distribution receives the available integer values as strings;
        the generated values are later mapped to keys according to their
        frequency in the current step.

        Returns:
            An instance of the configured distribution class.

        Raises:
            ValueError: If the configured distribution type is unsupported.
        """
        if self.dist_type == "normal":
            # Normal: values are sampled around the configured mean, with the
            # configured standard deviation controlling their spread.
            mean = self.config["distribution"]["mean"]
            stddev = self.config["distribution"]["stddev"]
            return NormalDistribution(
                self.create_key_array(self.num_keys), mean, stddev
            )
        elif self.dist_type == "uniform":
            # Uniform: each available value is selected with equal probability.
            return UniformDistribution(self.create_key_array(self.num_keys))
        elif self.dist_type == "poisson":
            # Poisson: lambda is the rate/expected count parameter used by the
            # distribution implementation.
            lam = self.config["distribution"]["lambda"]
            return PoissonDistribution(self.create_key_array(self.num_keys), lam)
        elif self.dist_type == "zipf":
            # Zipf: alpha controls how strongly probability is concentrated
            # toward the most frequent (lower-ranked) values.
            alpha = self.config["distribution"]["alpha"]
            return ZipfDistribution(self.create_key_array(self.num_keys), alpha)
        else:
            raise ValueError("Unsupported distribution type")

    def create_key_array(self, length, key=False):
        """
        Create a list of key names or numeric labels.

        Args:
            length (int): Number of elements to create.
            key (bool): If True, create labels such as "key0", "key1", etc.
                Otherwise, create string labels such as "0", "1", etc.

        Returns:
            list[str]: The generated labels.

        Examples:
            >>> create_key_array(3, key=True)
            ['key0', 'key1', 'key2']
            >>> create_key_array(3, key=False)
            ['0', '1', '2']
        """

        return [f"key{i}" if key else f"{i}" for i in range(length)]

    def adjust_or_create_key_dist(self, key_array, swap):
        """
        Create or update the ordering of keys by their intended frequency.

        On the initial step, the keys are shuffled to choose a starting order.
        On subsequent steps, adjacent keys may be swapped, allowing the frequency
        ranking to evolve gradually rather than being reshuffled completely.

        Args:
            key_array (list[str]): Keys ordered from highest to lowest intended
                frequency.
            swap (bool): If False, shuffle the list to create an initial ordering.
                If True, make a gradual update by attempting adjacent swaps.

        Returns:
            list[str]: The shuffled or updated key ordering.

        Note:
            The input list is modified in place and also returned.
        """
        if swap:
            n = len(key_array)
            prev_swap = False
            for i in range(n):
                # Determine if the key can move up, down, or stay in place
                possible_moves = [0]  # stay in place
                if i == n - 1:
                    possible_moves.append(-1)  # move up
                if i < n - 1:
                    possible_moves.append(1)  # move down
                move = random.choice(possible_moves)
                if move != 0 and not prev_swap:
                    # Swap the keys in the array
                    key_array[i], key_array[i + move] = (
                        key_array[i + move],
                        key_array[i],
                    )
                    prev_swap = True
                else:
                    prev_swap = False
            return key_array
        else:
            random.shuffle(key_array)
            return key_array

    def replace_step_with_keys(self, step, keys):
        """
        Map generated values to key names while preserving their frequencies.

        Values are ranked by their observed frequency (most common first), then
        mapped to keys in the supplied order. Consequently, the first key is
        assigned to the most frequent value, the second key to the next most
        frequent value, and so on.

        Args:
            step (list): Generated values for one simulation step.
            keys (list[str]): Key names ordered by intended frequency. There
                must be at least as many keys as distinct values in ``step``.

        Returns:
            list[str]: A new list in which each generated value is replaced
            by its mapped key.

        Example:
            >>> replace_step_with_keys(['a', 'b', 'a', 'c', 'a', 'b'], ['key0', 'key1', 'key2'])
            ['key0', 'key1', 'key0', 'key2', 'key0', 'key1']
            # Here 'a' is replaced by 'key0', 'b' by 'key1', and 'c' by 'key2'.

        Note:
            This maps distribution output onto the simulation's key names;
            it does not change the number of occurrences of each value.
        """
        freq = Counter(step)
        sorted_values = [item for item, _ in freq.most_common()]
        # print(f"Sorted Value: {sorted_values}")
        value_to_key = {value: keys[i] for i, value in enumerate(sorted_values)}
        return [value_to_key[value] for value in step]

    def generate_step(self, key_dist):
        """Generate one step of the key stream.

        A possible spike first adjusts the arrival rate. The configured
        distribution then generates values, which are mapped to key names
        according to ``key_dist``.

        Args:
            key_dist (list[str]): Keys ordered from highest to lowest intended
                frequency for this step.

        Returns:
            list[str]: Generated key names for this step.
        """
        # With the configured probability, apply a random percentage spike
        # to the current arrival rate. The initial rate is used as a lower bound.
        if random.uniform(0, 100) < self.spike_probability:
            change = random.uniform(-self.spike_magnitude, self.spike_magnitude)
            self.arrival_rate = max(
                math.ceil(self.arrival_rate * (1 + change / 100)),
                self.initial_arrival_rate,
            )

        step = self.distribution.generate(self.arrival_rate)
        # print(step)
        keys = self.replace_step_with_keys(step, key_dist)
        # print(keys)

        if self.arrival_rate_ot:
            # Apply the configured per-step arrival-rate trend after generating
            # this step. (The current expression is preserved as implemented.)
            self.arrival_rate += math.ceil(
                self.arrival_rate * (1 + self.arrival_rate_ot) / 100
            )

        return keys

    def generate_stream(self, output_file):
        """Generate and write one complete key stream.

        The key ordering is initialized by shuffling and then updated between
        steps. Each step is generated independently using ``generate_step``;
        per-key counts are logged before the step is appended to the output.

        Args:
            output_file (str): Destination file for this stream.
        """
        stream = []
        # Potential extensions:
        # - Add alternative models for how key-frequency rankings evolve over time.
        # - Add further arrival-rate patterns beyond the current spike and trend.
        #
        # The key list is maintained in descending intended-frequency order.
        key_dist = self.create_key_array(self.num_keys, True)
        for i in range(self.config["steps"]):
            # Shuffle the initial ordering at step 0; gradually update it afterward.
            key_dist = self.adjust_or_create_key_dist(key_dist, i != 0)

            step = self.generate_step(key_dist)
            sorted_key_count = dict(sorted(Counter(step).items()))
            log_key_statistics(self.key_logger, sorted_key_count, i)
            stream.append(" ".join(step))
        write_output(stream, output_file)

    def generate_input(self, output_file):
        """Generate all configured streams and write each to a separate file.

        Args:
            output_file (str): Base output path. A zero-based stream index is
                inserted before the file extension (for example,
                ``stream_output0.txt``).

        Example:
            With ``streams`` set to 3 and ``output_file`` set to
            ``stream_output.txt``, this method writes
            ``stream_output0.txt``, ``stream_output1.txt``, and
            ``stream_output2.txt``. Each file contains the configured number
            of steps generated with the selected distribution.
        """
        for i in range(self.config["streams"]):
            name, extension = os.path.splitext(output_file)
            self.generate_stream(f"{name}{i}{extension}")
